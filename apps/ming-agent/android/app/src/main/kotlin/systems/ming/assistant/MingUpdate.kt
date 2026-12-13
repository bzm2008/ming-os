package systems.ming.assistant

import android.util.Base64
import java.io.File
import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import org.json.JSONArray
import org.json.JSONObject
import java.math.BigDecimal
import java.security.MessageDigest
import java.util.concurrent.TimeUnit

internal data class MingUpdateResult(
    val message: String,
    val latestVersion: String? = null,
    val actionUrl: HttpUrl? = null,
    val fallbackUrl: HttpUrl? = null,
    val sha256: String? = null,
    val verified: Boolean = false,
    val size: Long? = null,
    val sourceUrl: HttpUrl? = null,
    val fallbackUsed: Boolean = false
)

/** Reads the Scallion release manifest. Only a manifest that passes Ed25519 verification is described as signed. */
internal class MingUpdateChecker(
    private val manifestUrls: List<HttpUrl> = parseManifestUrls(BuildConfig.MING_UPDATE_MANIFEST_URLS, BuildConfig.MING_UPDATE_MANIFEST_URL),
    private val publicKey: String = BuildConfig.MING_RELEASE_PUBLIC_KEY
) {
    private val http = OkHttpClient.Builder().callTimeout(12, TimeUnit.SECONDS).followRedirects(false).build()
    private val downloadHttp = http.newBuilder().callTimeout(10, TimeUnit.MINUTES).build()

    private fun fetch(client: OkHttpClient, request: Request): Response {
        val response = client.newCall(request).execute()
        if (!request.url.toString().startsWith(GITHUB_RELEASE_BASE) || !response.isRedirect) return response
        val redirect = response.use { it.header("Location")?.let(request.url::resolve) }
        if (redirect?.scheme != "https" || redirect.host != "release-assets.githubusercontent.com" ||
            redirect.port != 443 || redirect.username.isNotEmpty() || redirect.password.isNotEmpty()) {
            throw IOException("GitHub 更新重定向地址无效")
        }
        return client.newCall(request.newBuilder().url(redirect).build()).execute()
    }

    suspend fun download(update: MingUpdateResult, directory: File): File = withContext(Dispatchers.IO) {
        val url = update.actionUrl
        val expectedSize = update.size ?: 0
        require(update.verified && url != null && expectedSize > 0 && update.sha256 != null)
        if (!directory.isDirectory && !directory.mkdirs()) throw IOException("无法创建更新目录")
        val file = File.createTempFile("ming-tea-", ".apk", directory)
        var valid = false
        try {
            var lastError: IOException? = null
            for (downloadUrl in listOfNotNull(url, update.fallbackUrl).distinct()) {
                try {
                    val hash = MessageDigest.getInstance("SHA-256")
                    var received = 0L
                    val request = Request.Builder().url(downloadUrl).header("Accept-Encoding", "identity").build()
                    fetch(downloadHttp, request).use { response ->
                        val body = response.body
                        if (!response.isSuccessful || body == null) throw IOException("更新包下载失败")
                        body.byteStream().use { input ->
                            file.outputStream().use { output ->
                                val bytes = ByteArray(64 * 1024)
                                while (true) {
                                    val count = input.read(bytes)
                                    if (count == -1) break
                                    received += count
                                    if (received > expectedSize) throw IOException("更新包大小与签名清单不符")
                                    hash.update(bytes, 0, count)
                                    output.write(bytes, 0, count)
                                }
                            }
                        }
                    }
                    val digest = hash.digest().joinToString("") { "%02x".format(it.toInt() and 0xff) }
                    if (received != expectedSize || digest != update.sha256) throw IOException("更新包校验失败")
                    valid = true
                    return@withContext file
                } catch (error: IOException) {
                    lastError = error
                    file.delete()
                }
            }
            throw lastError ?: IOException("更新包下载失败")
        } finally {
            if (!valid) file.delete()
        }
    }

    suspend fun check(currentVersion: String): MingUpdateResult = withContext(Dispatchers.IO) {
        if (manifestUrls.isEmpty()) return@withContext MingUpdateResult("未配置更新清单地址")
        val failures = mutableListOf<String>()
        var notPublished = 0
        var best: MingUpdateResult? = null
        for ((index, manifestUrl) in manifestUrls.withIndex()) {
            if (index >= 2 && best != null) break
            try {
                val response = fetch(http, Request.Builder().url(manifestUrl).header("Accept", "application/json")
                    .header("Cache-Control", "no-store").build())
                response.use {
                    if (it.code == 404) { notPublished++; failures += "${manifestUrl.host}: 尚未发布更新清单"; return@use }
                    if (!it.isSuccessful) { failures += "${manifestUrl.host}: HTTP ${it.code}"; return@use }
                    val raw = it.body?.string().orEmpty()
                    if (raw.length > 256 * 1024) { failures += "${manifestUrl.host}: 更新清单过大"; return@use }
                    val manifest = try { JSONObject(raw) } catch (_: org.json.JSONException) {
                        failures += "${manifestUrl.host}: 更新清单格式无效"; return@use
                    }
                    val verification = verify(manifest)
                    if (verification == Verification.INVALID) { failures += "${manifestUrl.host}: 更新清单签名无效"; return@use }
                    val latest = manifest.optString("version")
                    val comparison = compareVersions(latest, currentVersion)
                    if (comparison == null) { failures += "${manifestUrl.host}: 清单缺少有效版本号"; return@use }
                    val verified = verification == Verification.VERIFIED
                    val platform = manifest.optJSONObject("platforms")?.optJSONObject("android-aarch64")
                    val asset = platform?.let(::asset)
                    if (asset == null) { failures += "${manifestUrl.host}: 暂无 Android 安装包"; return@use }
                    val githubSource = manifestUrl.host == "github.com"
                    val downloadUrl = if (githubSource) GITHUB_RELEASE_BASE.removeSuffix("/").toHttpUrl()
                        .newBuilder().addPathSegment(asset.first.pathSegments.last()).build() else asset.first
                    val note = when (verification) {
                        Verification.VERIFIED -> "清单 Ed25519 签名已验证"
                        Verification.NO_KEY -> "未验签：此安装包未内置发布公钥"
                        else -> "未验签：此系统不支持 Ed25519 校验"
                    }
                    val sourceNote = " · 来源 ${manifestUrl.host}" + if (index > 0) "（已从备用来源恢复）" else ""
                    val base = if (comparison <= 0) "已是最新版本（当前 $currentVersion，服务器 $latest）" else "发现新版本 $latest（当前 $currentVersion）"
                    val message = when {
                        comparison <= 0 -> "$base · $note$sourceNote"
                        !verified -> "服务器报告版本 $latest · $note$sourceNote\n请通过铭荼官网查看已发布的安装包"
                        else -> "$base · $note$sourceNote\n下载后将自动校验安装包。"
                    }
                    val action = if (comparison > 0 && verified) downloadUrl else if (comparison > 0) "https://sca-hub.cn/ming-tea".toHttpUrl() else null
                    val candidate = MingUpdateResult(message = message, latestVersion = latest, actionUrl = action,
                        fallbackUrl = if (githubSource && verified && comparison > 0) asset.first else null,
                        sha256 = asset.second, verified = verified, size = platform.optLong("size"),
                        sourceUrl = manifestUrl, fallbackUsed = index > 0)
                    val bestVersion = best?.latestVersion
                    if (bestVersion == null || (compareVersions(latest, bestVersion) ?: -1) > 0) best = candidate
                }
            } catch (_: java.io.IOException) {
                failures += "${manifestUrl.host}: 无法连接"
            }
        }
        best?.let { return@withContext it }
        if (notPublished == manifestUrls.size) return@withContext MingUpdateResult("生产服务器尚未发布更新清单")
        MingUpdateResult("所有更新来源均不可用：${failures.joinToString("；")}")
    }

    private enum class Verification { VERIFIED, INVALID, NO_KEY, UNSUPPORTED }

    private fun verify(manifest: JSONObject): Verification {
        val key = publicKey.trim()
        if (key.isEmpty()) return Verification.NO_KEY
        val signature = manifest.optString("manifest_signature")
        if (!Regex("[A-Za-z0-9_-]{86}").matches(signature)) return Verification.INVALID
        val body = JSONObject(manifest.toString()).apply { remove("manifest_signature") }
        return try {
            if (MingManifestSignature.verify(key, canonicalJson(body).toByteArray(Charsets.UTF_8),
                    Base64.decode(signature, Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP)))
                Verification.VERIFIED else Verification.INVALID
        } catch (_: Exception) {
            Verification.INVALID
        }
    }

    companion object {
        private const val GITHUB_RELEASE_BASE = "https://github.com/bzm2008/ming-os/releases/download/ming-tea-preview/"

        fun parseManifestUrls(raw: String, legacy: String): List<HttpUrl> = (raw.split(',').map(String::trim).filter(String::isNotEmpty).ifEmpty {
            listOf(legacy.trim()).filter(String::isNotEmpty)
        }).mapNotNull { it.toHttpUrlOrNull()?.takeIf { url -> url.scheme == "https" && url.username.isEmpty() && url.password.isEmpty() && url.fragment == null } }.distinct()

        fun asset(value: JSONObject): Pair<HttpUrl, String>? {
            val url = value.optString("url").toHttpUrlOrNull() ?: return null
            val sha = value.optString("sha256")
            if (url.scheme != "https" || url.username.isNotEmpty() || url.password.isNotEmpty() || url.fragment != null ||
                !Regex("[a-f0-9]{64}").matches(sha) || value.optLong("size", 0) < 1) return null
            return url to sha
        }

        fun compareVersions(left: String, right: String): Int? {
            fun parts(value: String): Pair<List<Long>, String>? {
                val match = Regex("^v?(\\d+)(?:\\.(\\d+))?(?:\\.(\\d+))?(?:-([0-9A-Za-z.-]+))?(?:\\+[0-9A-Za-z.-]+)?$").find(value.trim()) ?: return null
                val core = match.groupValues.slice(1..3).map { it.ifEmpty { "0" }.toLongOrNull() ?: return null }
                return core to match.groupValues[4]
            }
            val a = parts(left) ?: return null
            val b = parts(right) ?: return null
            for (index in a.first.indices) if (a.first[index] != b.first[index]) return if (a.first[index] > b.first[index]) 1 else -1
            if (a.second != b.second) return if (a.second.isEmpty()) 1 else -1
            if (a.second.isEmpty()) return 0
            return a.second.compareTo(b.second, ignoreCase = true).coerceIn(-1, 1)
        }

        /** Same canonical form as lib/release-manifest.mjs: sorted keys, JSON.stringify scalars. */
        fun canonicalJson(value: Any?): String = when (value) {
            null, JSONObject.NULL -> "null"
            is JSONObject -> value.keys().asSequence().sorted().joinToString(",", "{", "}") { key ->
                quote(key) + ":" + canonicalJson(value.opt(key))
            }
            is JSONArray -> (0 until value.length()).joinToString(",", "[", "]") { canonicalJson(value.opt(it)) }
            is String -> quote(value)
            is Boolean -> value.toString()
            is Int, is Long -> value.toString()
            is Double -> if (value % 1.0 == 0.0 && kotlin.math.abs(value) < 1e21) value.toLong().toString() else value.toString()
            is BigDecimal -> value.stripTrailingZeros().toPlainString()
            is Number -> value.toString()
            else -> quote(value.toString())
        }

        private fun quote(value: String): String = buildString {
            append('"')
            for (character in value) when (character) {
                '"' -> append("\\\"")
                '\\' -> append("\\\\")
                '\b' -> append("\\b")
                '\u000c' -> append("\\f")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                else -> if (character.code < 0x20) append(String.format("\\u%04x", character.code)) else append(character)
            }
            append('"')
        }
    }
}
