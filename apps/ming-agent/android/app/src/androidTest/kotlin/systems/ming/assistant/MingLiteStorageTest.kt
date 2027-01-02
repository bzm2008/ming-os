package systems.ming.assistant

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.nio.file.Files
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import okhttp3.HttpUrl.Companion.toHttpUrl

@RunWith(AndroidJUnit4::class)
class MingLiteStorageTest {
    @Test
    fun androidPrivateStorageSupportsExtractionExecutablePermissionsAndAtomicActivation() {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val directory = Files.createTempDirectory(context.noBackupFilesDir.toPath(), "ming-lite-test-").toFile()
        try {
            val files = mapOf("rootfs/etc/os-release" to "ID=ming-os-lite\n",
                "rootfs/usr/bin/node" to "test fixture", "rootfs/usr/bin/dash" to "test fixture",
                "rootfs/opt/ming-agent/bin/launch.mjs" to "// test fixture",
                "rootfs/opt/ming-agent/bin/lite.mjs" to "// test fixture")
            val archive = File(directory, "test.zip")
            ZipOutputStream(archive.outputStream()).use { zip ->
                val index = JSONObject().put("executables", JSONArray().put("rootfs/usr/bin/node"))
                    .put("symlinks", JSONObject().put("rootfs/bin", "/usr/bin"))
                for ((name, value) in files + ("ming-lite-files.json" to index.toString())) {
                    zip.putNextEntry(ZipEntry(name))
                    zip.write(value.toByteArray())
                    zip.closeEntry()
                }
            }
            val stage = File(directory, "staging").apply { mkdirs() }
            MingLiteInstaller.extract(archive, stage, files.values.sumOf { it.toByteArray().size.toLong() })
            assertTrue(File(stage, "rootfs/bin/node").canExecute())
            val release = MingLiteRelease("0.1.0-preview", "arm64-v8a", "https://example.invalid/test.zip".toHttpUrl(),
                archive.length(), 100, "a".repeat(64))
            MingLiteInstaller.activate(directory, stage, release)
            assertEquals(release.version, MingLiteInstaller(directory, "", "").installedVersion())
            assertFalse(stage.exists())
        } finally { MingLiteInstaller.removeTemporaryTree(directory) }
    }
}
