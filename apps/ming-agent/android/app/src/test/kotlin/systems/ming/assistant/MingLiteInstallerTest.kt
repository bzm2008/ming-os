package systems.ming.assistant

import kotlinx.coroutines.runBlocking
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.nio.file.Files
import java.security.KeyPairGenerator
import java.security.Signature
import java.util.Base64
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

class MingLiteInstallerTest {
    @get:Rule val temporary = TemporaryFolder()
    private val keys = KeyPairGenerator.getInstance("Ed25519").generateKeyPair()
    private val publicKey = Base64.getEncoder().encodeToString(keys.public.encoded)

    private fun manifest(): JSONObject = JSONObject().put("schema", 1).put("id", "ming-os-lite")
        .put("base", "debian-13").put("version", "0.1.0-preview")
        .put("platforms", JSONObject().put("arm64-v8a", JSONObject()
            .put("url", "https://example.invalid/ming-lite.zip").put("size", 123)
            .put("unpackedSize", 256).put("sha256", "a".repeat(64))))

    private fun signed(value: JSONObject): JSONObject {
        val signature = Signature.getInstance("Ed25519").apply {
            initSign(keys.private)
            update(MingUpdateChecker.canonicalJson(value).toByteArray(Charsets.UTF_8))
        }.sign()
        return value.put("manifest_signature", Base64.getUrlEncoder().withoutPadding().encodeToString(signature))
    }

    @Test
    fun noticeMustBeCurrentBeforeAnyComponentLookup() = runBlocking {
        val installer = MingLiteInstaller(temporary.newFolder(), "https://example.invalid/manifest", publicKey)
        for (consent in listOf("", "old-notice")) {
            try {
                installer.check(consent, listOf("arm64-v8a"))
                fail("Missing or outdated consent must be rejected before network access")
            } catch (expected: IllegalArgumentException) {
                assertTrue(expected.message!!.contains("须知"))
            }
        }
    }

    @Test
    fun unpublishedComponentsGiveAnHonestStateWithoutDownloads() = runBlocking {
        val installer = MingLiteInstaller(temporary.newFolder(), "", "")
        assertFalse(installer.configured)
        assertNull(installer.installedVersion())
        try {
            installer.check(MING_LITE_NOTICE_VERSION, listOf("arm64-v8a"))
            fail("Unpublished components must not look installed")
        } catch (expected: IllegalStateException) {
            assertTrue(expected.message!!.contains("尚未发布"))
        }
    }

    @Test
    fun verifiesSignedReleaseAndDeviceArchitecture() {
        val signed = signed(manifest())
        val release = MingLiteInstaller.parseSignedRelease(signed, publicKey, listOf("arm64-v8a"))
        assertEquals("0.1.0-preview", release.version)
        assertEquals(123L, release.size)
        assertTrue(MingLiteInstaller.requiredSpace(release) > release.size + release.unpackedSize)
        assertThrows(IllegalArgumentException::class.java) {
            MingLiteInstaller.parseSignedRelease(signed, publicKey, listOf("x86_64"))
        }
    }

    @Test
    fun tamperedManifestAndUntrustedKeyAreRejected() {
        val changed = signed(manifest()).put("version", "0.2.0")
        assertThrows(IllegalArgumentException::class.java) {
            MingLiteInstaller.parseSignedRelease(changed, publicKey, listOf("arm64-v8a"))
        }
        val otherKey = Base64.getEncoder().encodeToString(KeyPairGenerator.getInstance("Ed25519").generateKeyPair().public.encoded)
        assertThrows(IllegalArgumentException::class.java) {
            MingLiteInstaller.parseSignedRelease(signed(manifest()), otherKey, listOf("arm64-v8a"))
        }
    }

    @Test
    fun signedManifestStillRequiresHttpsAndBoundedSizes() {
        for ((field, value) in listOf("url" to "http://example.invalid/root.zip", "size" to 0,
            "unpackedSize" to Long.MAX_VALUE)) {
            val manifest = manifest()
            manifest.getJSONObject("platforms").getJSONObject("arm64-v8a").put(field, value)
            assertThrows(IllegalArgumentException::class.java) {
                MingLiteInstaller.parseSignedRelease(signed(manifest), publicKey, listOf("arm64-v8a"))
            }
        }
    }

    private fun runtimeFiles() = linkedMapOf(
        "rootfs/etc/os-release" to "ID=ming-os-lite\nID_LIKE=debian\n",
        "rootfs/usr/bin/node" to "test fixture",
        "rootfs/usr/bin/dash" to "test fixture",
        "rootfs/opt/ming-agent/bin/launch.mjs" to "// test fixture",
        "rootfs/opt/ming-agent/bin/lite.mjs" to "// test fixture"
    )

    private fun archive(files: Map<String, String>, links: JSONObject = JSONObject()): File {
        val archive = temporary.newFile()
        ZipOutputStream(archive.outputStream()).use { zip ->
            val index = JSONObject().put("symlinks", links).put("executables", JSONArray().put("rootfs/usr/bin/node"))
            for ((name, text) in files + ("ming-lite-files.json" to index.toString())) {
                zip.putNextEntry(ZipEntry(name))
                zip.write(text.toByteArray())
                zip.closeEntry()
            }
        }
        return archive
    }

    private fun Map<String, String>.byteSize(): Long = values.sumOf { it.toByteArray().size.toLong() }

    @Test
    fun extractsFilesAndRebasesGuestAbsoluteSymlinksInsidePrivateRoot() {
        val files = runtimeFiles()
        val stage = temporary.newFolder()
        val links = JSONObject().put("rootfs/bin", "/usr/bin").put("rootfs/usr/bin/sh", "dash")
        MingLiteInstaller.extract(archive(files, links), stage, files.byteSize())
        assertTrue(File(stage, "rootfs/bin/sh").isFile)
        assertFalse(Files.readSymbolicLink(File(stage, "rootfs/bin").toPath()).isAbsolute)
        assertTrue(File(stage, "rootfs/usr/bin/node").canExecute())
    }

    @Test
    fun rejectsArchiveTraversalAndExpandedSizeMismatch() {
        val files = runtimeFiles()
        for (path in listOf("rootfs/../../escape", "/escape", "rootfs/../escape", "rootfs\\escape")) {
            assertThrows(IllegalArgumentException::class.java) {
                MingLiteInstaller.extract(archive(files + (path to "bad")), temporary.newFolder(), files.byteSize() + 3)
            }
        }
        assertThrows(IllegalArgumentException::class.java) {
            MingLiteInstaller.extract(archive(files), temporary.newFolder(), files.byteSize() - 1)
        }
        assertThrows(IllegalArgumentException::class.java) {
            MingLiteInstaller.extract(archive(files), temporary.newFolder(), files.byteSize() + 1)
        }
    }

    @Test
    fun rejectsEscapingAndOverlappingSymlinks() {
        val files = runtimeFiles()
        for (links in listOf(JSONObject().put("rootfs/escape", "../../outside"),
            JSONObject().put("rootfs/bin", "/usr/bin").put("rootfs/bin/child", "dash"),
            JSONObject().put("rootfs/usr/bin/node", "dash"))) {
            assertThrows(IllegalArgumentException::class.java) {
                MingLiteInstaller.extract(archive(files, links), temporary.newFolder(), files.byteSize())
            }
        }
    }

    @Test
    fun retryActivatesANewTreeAndPreservesWorkspaceAndPreviousRuntime() {
        val directory = temporary.newFolder()
        val workspace = File(directory, "workspace").apply { mkdirs() }
        val userFile = File(workspace, "report.txt").apply { writeText("keep me") }
        val release = MingLiteInstaller.parseSignedRelease(signed(manifest()), publicKey, listOf("arm64-v8a"))
        fun installTree() {
            val stage = temporary.newFolder()
            val files = runtimeFiles()
            MingLiteInstaller.extract(archive(files), stage, files.byteSize())
            MingLiteInstaller.activate(directory, stage, release)
        }
        installTree()
        val first = File(directory, "active.json").readText()
        installTree()
        assertNotEquals(first, File(directory, "active.json").readText())
        assertEquals(2, File(directory, "versions").list()!!.size)
        assertEquals("keep me", userFile.readText())
        assertEquals(release.version, MingLiteInstaller(directory, "", "").installedVersion())
    }

    @Test
    fun cancellationDuringExtractionLeavesActiveRuntimeUntouched() {
        val directory = temporary.newFolder()
        val active = File(directory, "active.json").apply { writeText("existing runtime") }
        val files = runtimeFiles()
        assertThrows(java.util.concurrent.CancellationException::class.java) {
            MingLiteInstaller.extract(archive(files), temporary.newFolder(), files.byteSize()) {
                throw java.util.concurrent.CancellationException("cancelled")
            }
        }
        assertEquals("existing runtime", active.readText())
    }

    @Test
    fun temporaryCleanupNeverFollowsSymlinksOrDeletesTheirTargets() {
        val outside = temporary.newFolder()
        val keep = File(outside, "user.txt").apply { writeText("keep") }
        val stage = temporary.newFolder()
        Files.createSymbolicLink(File(stage, "outside").toPath(), outside.toPath())
        Files.createSymbolicLink(File(stage, "cycle").toPath(), stage.toPath())
        MingLiteInstaller.removeTemporaryTree(stage)
        assertFalse(stage.exists())
        assertEquals("keep", keep.readText())
    }
}
