package systems.ming.assistant

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File

/** Guest programs run through APK-installed PRoot. No shell command concatenation. */
internal class MingLiteRuntime(context: Context) {
    private val base = File(context.noBackupFilesDir, "ming-os-lite")
    private val native = File(context.applicationInfo.nativeLibraryDir)
    private val installer = MingLiteInstaller(base)
    val available: Boolean get() = File(native, "libming_proot.so").canExecute() &&
        File(native, "libming_loader.so").canExecute() && installer.activeRootfs() != null

    fun start(arguments: List<String>, identity: String, environment: Map<String, String> = emptyMap()): Process {
        check(available) { "本机运行组件尚未就绪，请先安装匹配的 Ming OS Lite 版本。" }
        val rootfs = requireNotNull(installer.activeRootfs())
        require(Regex("[a-f0-9]{64}").matches(identity)) { "无效的本机账户空间" }
        require(arguments.isNotEmpty() && arguments.all { '\u0000' !in it })
        val account = File(base, "accounts/$identity").apply { mkdirs() }
        val work = File(account, "workspace").apply { mkdirs() }
        val state = File(account, "state").apply { mkdirs() }
        val temporary = File(base, "tmp").apply { mkdirs() }
        val command = listOf(File(native, "libming_proot.so").path, "--kill-on-exit", "--link2symlink",
            "-0", "-r", rootfs.path, "-b", "/dev", "-b", "/proc", "-b", "/sys",
            "-b", "${work.path}:/workspace", "-b", "${state.path}:/ming-state",
            "-b", "${temporary.path}:/tmp", "-w", "/workspace") + arguments
        return ProcessBuilder(command).directory(base).apply {
            environment().clear()
            environment().putAll(mapOf("PATH" to "/usr/bin:/bin", "HOME" to "/ming-state",
                "TMPDIR" to temporary.path, "PROOT_TMP_DIR" to temporary.path,
                "PROOT_LOADER" to File(native, "libming_loader.so").path,
                "PROOT_NO_SECCOMP" to "1", "LD_LIBRARY_PATH" to native.path,
                "LANG" to "C.UTF-8", "SSL_CERT_FILE" to "/etc/ssl/certs/ca-certificates.crt"))
            environment().putAll(environment)
        }.start()
    }

    suspend fun probe(): String = withContext(Dispatchers.IO) {
        val process = start(listOf("/usr/bin/node", "--input-type=module", "-e",
            "import {readFileSync} from 'node:fs'; console.log(JSON.stringify({node:process.version,platform:process.platform,arch:process.arch,os:readFileSync('/etc/os-release','utf8')}));"),
            "0".repeat(64))
        try {
            val errors = StringBuilder()
            val drain = Thread { process.errorStream.bufferedReader().useLines { lines ->
                lines.forEach { if (errors.length < 8192) errors.appendLine(it) }
            } }.apply { start() }
            check(process.waitFor(30, java.util.concurrent.TimeUnit.SECONDS)) { "Linux 启动验证超时" }
            drain.join(1000)
            check(process.exitValue() == 0) { "Linux 启动失败 ${errors.toString().take(1000)}" }
            process.inputStream.bufferedReader().readText().take(8192)
        } finally { process.destroy() }
    }
}
