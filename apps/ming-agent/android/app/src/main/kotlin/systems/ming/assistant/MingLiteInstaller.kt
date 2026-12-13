package systems.ming.assistant

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.security.MessageDigest
import java.util.Base64
import java.util.UUID
import java.util.concurrent.TimeUnit
import java.util.zip.ZipInputStream
import kotlin.coroutines.coroutineContext

internal const val MING_LITE_NOTICE_VERSION = "2026-12-12.1"

internal data class MingLiteRelease(
    val version: String,
    val abi: String,
    val url: HttpUrl,
    val size: Long,
    val unpackedSize: Long,
    val sha256: String
) {
    val directoryName: String get() = "$version-${sha256.take(16)}"
}

/** Only called after an explicit, versioned notice acknowledgement. No startup downloads. */
internal class MingLiteInstaller(
    private val directory: File,
    private val manifestUrl: String = BuildConfig.MING_LITE_MANIFEST_URL,
    private val publicKey: String = BuildConfig.MING_LITE_PUBLIC_KEY,
    private val http: OkHttpClient = OkHttpClient.Builder().connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS).followRedirects(false).followSslRedirects(false).build()
) {
    val configured: Boolean get() = manifestUrl.isNotBlank() && publicKey.isNotBlank()

    suspend fun check(acceptedNotice: String, supportedAbis: List<String>): MingLiteRelease = withContext(Dispatchers.IO) {
        requireConsent(acceptedNotice)
        check(configured) { "Ming OS Lite 组件尚未发布，当前继续使用远程主机。" }
        val manifest = openHttps(manifestUrl.toHttpUrl(), 30).use { input ->
            val bytes = input.readNBytesCompat(128 * 1024 + 1)
            require(bytes.size <= 128 * 1024) { "本机组件清单过大" }
            JSONObject(bytes.toString(Charsets.UTF_8))
        }
        parseSignedRelease(manifest, publicKey, supportedAbis)
    }

    suspend fun install(
        release: MingLiteRelease,
        acceptedNotice: String,
        onProgress: (String) -> Unit
    ): Unit = withContext(Dispatchers.IO) {
        requireConsent(acceptedNotice)
        // Re-read the signed channel to prevent installing a withdrawn or changed release.
        val current = check(acceptedNotice, listOf(release.abi))
        require(current == release) { "组件清单已变化，请重新检查后安装" }
        require(directory.usableParentSpace() >= requiredSpace(release)) { "手机存储空间不足，请清理空间后重试" }
        directory.mkdirs()
        FileOutputStream(File(directory, ".install-lock"), true).channel.use { channel ->
            val lock = try { channel.tryLock() } catch (_: java.nio.channels.OverlappingFileLockException) { null }
            check(lock != null) { "本机组件正在安装，请稍候" }
            lock.use {
                // A killed process may leave its temporary download or extraction behind.
                val temporaryName = Regex("(?:staging-[a-f0-9-]{36}|download-[a-f0-9-]{36}\\.part)")
                directory.listFiles()?.filter { temporaryName.matches(it.name) }?.forEach(::removeTemporaryTree)
                val stage = File(directory, "staging-${UUID.randomUUID()}")
                val archive = File(directory, "download-${UUID.randomUUID()}.part")
                try {
                    stage.mkdirs()
                    onProgress("正在下载组件…")
                    openHttps(release.url, 15 * 60).use { input ->
                        FileOutputStream(archive).use { output ->
                            val digest = MessageDigest.getInstance("SHA-256")
                            var received = 0L
                            var previousPercent = -1
                            val buffer = ByteArray(64 * 1024)
                            while (true) {
                                coroutineContext.ensureActive()
                                val count = input.read(buffer)
                                if (count < 0) break
                                received += count
                                require(received <= release.size) { "组件大小超出签名清单" }
                                digest.update(buffer, 0, count)
                                output.write(buffer, 0, count)
                                val percent = (received * 100 / release.size).toInt()
                                if (percent != previousPercent) {
                                    previousPercent = percent
                                    onProgress("正在下载组件 $percent%")
                                }
                            }
                            require(received == release.size && digest.digest().hex() == release.sha256) { "组件校验失败，请重新下载" }
                            output.fd.sync()
                        }
                    }
                    coroutineContext.ensureActive()
                    onProgress("正在解压和校验…")
                    val context = coroutineContext
                    extract(archive, stage, release.unpackedSize) { context.ensureActive() }
                    coroutineContext.ensureActive()
                    activate(directory, stage, release)
                    onProgress("组件已安装。当前对话继续使用远程主机。")
                } finally {
                    // These are fresh, installer-owned paths. Never remove the workspace or active version.
                    removeTemporaryTree(stage)
                    archive.delete()
                }
            }
        }
    }

    fun activeRootfs(): File? = try {
        val record = JSONObject(File(directory, "active.json").readText())
        val target = record.getString("directory")
        val rootfs = File(directory, "versions/$target/rootfs")
        if (Regex("[0-9A-Za-z.-]+-[a-f0-9]{16}-[a-f0-9-]{36}").matches(target) &&
            rootfs.canonicalFile.parentFile?.parentFile == File(directory, "versions").canonicalFile &&
            File(rootfs, "etc/os-release").isFile) rootfs else null
    } catch (_: Exception) { null }

    fun installedVersion(): String? = if (activeRootfs() == null) null else try {
        JSONObject(File(directory, "active.json").readText()).getString("version")
    } catch (_: Exception) { null }

    private fun openHttps(initial: HttpUrl, timeoutSeconds: Long): InputStream {
        var url = initial
        repeat(6) {
            require(url.scheme == "https" && url.username.isEmpty() && url.password.isEmpty() && url.fragment == null) {
                "组件地址必须使用 HTTPS"
            }
            val call = http.newCall(Request.Builder().url(url).header("Accept-Encoding", "identity").build())
            call.timeout().timeout(timeoutSeconds, TimeUnit.SECONDS)
            val response = call.execute()
            if (response.code in listOf(301, 302, 303, 307, 308)) {
                val location = response.header("Location")
                response.close()
                url = location?.let(url::resolve) ?: throw IOException("组件下载重定向无效")
            } else {
                if (!response.isSuccessful || response.body == null) {
                    val code = response.code
                    response.close()
                    throw IOException("组件服务返回 HTTP $code")
                }
                // Closing this stream closes OkHttp's response body and connection allocation.
                return response.body!!.byteStream()
            }
        }
        throw IOException("组件下载重定向次数过多")
    }

    companion object {
        internal fun removeTemporaryTree(file: File) {
            if (!Files.exists(file.toPath(), java.nio.file.LinkOption.NOFOLLOW_LINKS)) return
            Files.walkFileTree(file.toPath(), object : java.nio.file.SimpleFileVisitor<java.nio.file.Path>() {
                override fun visitFile(path: java.nio.file.Path, attributes: java.nio.file.attribute.BasicFileAttributes): java.nio.file.FileVisitResult {
                    Files.delete(path)
                    return java.nio.file.FileVisitResult.CONTINUE
                }
                override fun postVisitDirectory(path: java.nio.file.Path, error: IOException?): java.nio.file.FileVisitResult {
                    if (error != null) throw error
                    Files.delete(path)
                    return java.nio.file.FileVisitResult.CONTINUE
                }
            })
        }

        fun requireConsent(acceptedNotice: String) {
            require(acceptedNotice == MING_LITE_NOTICE_VERSION) { "请先阅读并同意本机运行须知" }
        }

        fun parseSignedRelease(manifest: JSONObject, publicKey: String, abis: List<String>): MingLiteRelease {
            val signature = manifest.getString("manifest_signature")
            val unsigned = JSONObject(manifest.toString()).apply { remove("manifest_signature") }
            require(MingManifestSignature.verify(publicKey,
                MingUpdateChecker.canonicalJson(unsigned).toByteArray(Charsets.UTF_8),
                Base64.getUrlDecoder().decode(signature))) { "本机组件清单签名无效" }
            require(manifest.getInt("schema") == 1 && manifest.getString("id") == "ming-os-lite" &&
                manifest.getString("base") == "debian-13") { "不兼容的本机组件清单" }
            val version = manifest.getString("version")
            require(Regex("[0-9]+(?:\\.[0-9]+){1,3}(?:-[a-zA-Z0-9.-]+)?").matches(version)) { "组件版本号无效" }
            val platforms = manifest.getJSONObject("platforms")
            val abi = abis.firstOrNull { it == "arm64-v8a" && platforms.has(it) }
                ?: throw IllegalArgumentException("当前设备没有可用的 Ming OS Lite 组件，仅支持 ARM64")
            val platform = platforms.getJSONObject(abi)
            val asset = MingUpdateChecker.asset(platform) ?: throw IllegalArgumentException("组件下载信息无效")
            val size = platform.getLong("size")
            val unpackedSize = platform.getLong("unpackedSize")
            require(size in 1..2L * 1024 * 1024 * 1024 && unpackedSize in 1..8L * 1024 * 1024 * 1024) { "组件大小无效" }
            return MingLiteRelease(version, abi, asset.first, size, unpackedSize, asset.second)
        }

        fun requiredSpace(release: MingLiteRelease): Long = release.size + release.unpackedSize + 128L * 1024 * 1024

        /** The packager records symlinks separately, so ZIP entries can never traverse them. */
        fun extract(archive: File, stage: File, unpackedSize: Long, checkCancelled: () -> Unit = {}) {
            val root = stage.toPath().toAbsolutePath().normalize()
            fun target(name: String): java.nio.file.Path {
                require(name.isNotBlank() && !name.startsWith('/') && '\\' !in name && '\u0000' !in name) { "组件包含非法路径" }
                val path = root.resolve(name).normalize()
                require(path.startsWith(root.resolve("rootfs")) && path != root.resolve("rootfs")) { "组件包含越界路径" }
                require(name.split('/').none { it == ".." || it == "." }) { "组件包含越界路径" }
                return path
            }
            var descriptor: JSONObject? = null
            var total = 0L
            var entries = 0
            val names = mutableSetOf<String>()
            ZipInputStream(archive.inputStream().buffered()).use { zip ->
                while (true) {
                    checkCancelled()
                    val entry = zip.nextEntry ?: break
                    require(++entries <= 200_000 && names.add(entry.name)) { "组件文件目录无效" }
                    if (entry.name == "ming-lite-files.json") {
                        val bytes = zip.readNBytesCompat(4 * 1024 * 1024 + 1)
                        require(bytes.size <= 4 * 1024 * 1024) { "组件文件索引过大" }
                        descriptor = JSONObject(bytes.toString(Charsets.UTF_8))
                    } else {
                        val path = target(entry.name.trimEnd('/'))
                        if (entry.isDirectory) Files.createDirectories(path)
                        else {
                            Files.createDirectories(path.parent)
                            require(!Files.exists(path)) { "组件包含重复文件" }
                            Files.newOutputStream(path).use { output ->
                                val buffer = ByteArray(64 * 1024)
                                while (true) {
                                    checkCancelled()
                                    val count = zip.read(buffer)
                                    if (count < 0) break
                                    total += count
                                    require(total <= unpackedSize) { "组件解压大小超出清单" }
                                    output.write(buffer, 0, count)
                                }
                            }
                        }
                    }
                }
            }
            require(total == unpackedSize) { "组件解压大小与清单不符" }
            val index = requireNotNull(descriptor) { "组件缺少文件索引" }
            val executables = index.getJSONArray("executables")
            for (i in 0 until executables.length()) {
                val file = target(executables.getString(i)).toFile()
                require(file.isFile && file.setExecutable(true, true)) { "无法设置组件文件权限" }
            }
            val links = index.getJSONObject("symlinks")
            val linkPaths = links.keys().asSequence().associateWith(::target)
            for ((name, path) in linkPaths) {
                checkCancelled()
                require(linkPaths.values.none { path != it && path.startsWith(it) }) { "组件符号链接目录无效" }
                require(!Files.exists(path, java.nio.file.LinkOption.NOFOLLOW_LINKS)) { "组件符号链接覆盖文件" }
                val destination = links.getString(name)
                require('\\' !in destination && '\u0000' !in destination) { "组件符号链接无效" }
                val resolved = (if (destination.startsWith('/')) root.resolve("rootfs").resolve(destination.trimStart('/'))
                    else path.parent.resolve(destination)).normalize()
                require(resolved.startsWith(root.resolve("rootfs"))) { "组件符号链接越界" }
                Files.createDirectories(path.parent)
                Files.createSymbolicLink(path, path.parent.relativize(resolved))
            }
            val osRelease = root.resolve("rootfs/etc/os-release").toFile()
            require(osRelease.isFile && osRelease.readText().lineSequence().any { it == "ID=ming-os-lite" || it == "ID=\"ming-os-lite\"" }) {
                "组件缺少 Ming OS Lite 系统标识"
            }
            for (name in listOf("rootfs/usr/bin/node", "rootfs/opt/ming-agent/bin/launch.mjs",
                "rootfs/opt/ming-agent/bin/lite.mjs")) {
                require(target(name).toFile().isFile) { "组件缺少铭荼运行文件" }
            }
        }

        fun activate(directory: File, stage: File, release: MingLiteRelease) {
            val versions = File(directory, "versions").apply { mkdirs() }
            // A unique immutable tree makes a retry safe even if the previous pointer write failed.
            val version = File(versions, "${release.directoryName}-${UUID.randomUUID()}")
            Files.move(stage.toPath(), version.toPath(), StandardCopyOption.ATOMIC_MOVE)
            val pending = File(directory, "active-${UUID.randomUUID()}.json")
            try {
                val record = JSONObject().put("version", release.version).put("directory", version.name)
                    .put("sha256", release.sha256).put("abi", release.abi)
                FileOutputStream(pending).use { it.write(record.toString().toByteArray(Charsets.UTF_8)); it.fd.sync() }
                Files.move(pending.toPath(), File(directory, "active.json").toPath(),
                    StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
            } finally { pending.delete() }
        }
    }
}

private fun File.usableParentSpace(): Long {
    var path: File? = this
    while (path != null && !path.exists()) path = path.parentFile
    return path?.usableSpace ?: 0L
}

private fun ByteArray.hex(): String = joinToString("") { "%02x".format(it.toInt() and 0xff) }

private fun InputStream.readNBytesCompat(limit: Int): ByteArray {
    val output = java.io.ByteArrayOutputStream()
    val bytes = ByteArray(8192)
    while (output.size() < limit) {
        val count = read(bytes, 0, minOf(bytes.size, limit - output.size()))
        if (count < 0) break
        output.write(bytes, 0, count)
    }
    return output.toByteArray()
}
