package systems.ming.assistant

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters
import org.bouncycastle.crypto.signers.Ed25519Signer
import java.security.SecureRandom
import okio.Buffer
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayOutputStream
import java.nio.file.Files
import java.security.MessageDigest
import java.util.Base64
import java.util.concurrent.atomic.AtomicInteger
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/** Exercises the production HTTPS downloader with isolated signing and TLS keys. */
@RunWith(AndroidJUnit4::class)
class MingLiteDownloadTest {
    @Test
    fun consentHttpsDownloadRecheckAndCorruptionPreserveInstalledVersion() = runBlocking {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val directory = Files.createTempDirectory(context.noBackupFilesDir.toPath(), "lite-download-").toFile()
        val certificate = HeldCertificate.Builder().commonName("localhost").addSubjectAlternativeName("localhost").build()
        val serverTls = HandshakeCertificates.Builder().heldCertificate(certificate).build()
        val clientTls = HandshakeCertificates.Builder().addTrustedCertificate(certificate.certificate).build()
        val http = OkHttpClient.Builder().sslSocketFactory(clientTls.sslSocketFactory(), clientTls.trustManager)
            .followRedirects(false).followSslRedirects(false).build()
        val server = MockWebServer().apply { useHttps(serverTls.sslSocketFactory(), false); start() }
        val privateKey = Ed25519PrivateKeyParameters(SecureRandom())
        val publicKey = byteArrayOf(0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00) +
            privateKey.generatePublicKey().encoded
        val files = mapOf("rootfs/etc/os-release" to "ID=ming-os-lite\n",
            "rootfs/usr/bin/node" to "download test fixture",
            "rootfs/opt/ming-agent/bin/launch.mjs" to "// download test fixture",
            "rootfs/opt/ming-agent/bin/lite.mjs" to "// download test fixture")
        val archive = ByteArrayOutputStream().apply {
            ZipOutputStream(this).use { zip ->
                val index = JSONObject().put("executables", JSONArray().put("rootfs/usr/bin/node"))
                    .put("symlinks", JSONObject()).toString()
                for ((name, text) in files + ("ming-lite-files.json" to index)) {
                    zip.putNextEntry(ZipEntry(name))
                    zip.write(text.toByteArray())
                    zip.closeEntry()
                }
            }
        }.toByteArray()
        fun manifest(version: String): String {
            val document = JSONObject().put("schema", 1).put("id", "ming-os-lite").put("base", "debian-13")
                .put("version", version).put("platforms", JSONObject().put("arm64-v8a", JSONObject()
                    .put("url", server.url("/runtime.zip")).put("size", archive.size)
                    .put("unpackedSize", files.values.sumOf { it.toByteArray().size })
                    .put("sha256", MessageDigest.getInstance("SHA-256").digest(archive).joinToString("") { "%02x".format(it) })))
            val body = MingUpdateChecker.canonicalJson(document).toByteArray()
            val signature = Ed25519Signer().run {
                init(true, privateKey)
                update(body, 0, body.size)
                generateSignature()
            }
            return document.put("manifest_signature", Base64.getUrlEncoder().withoutPadding().encodeToString(signature)).toString()
        }
        var channel = manifest("0.1.0-preview")
        var corrupt = false
        val downloads = AtomicInteger()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when (request.path) {
                "/latest.json" -> MockResponse().setBody(channel)
                "/runtime.zip" -> {
                    downloads.incrementAndGet()
                    MockResponse().setBody(Buffer().write(if (corrupt) ByteArray(archive.size) else archive))
                }
                else -> MockResponse().setResponseCode(404)
            }
        }
        val installer = MingLiteInstaller(directory, server.url("/latest.json").toString(),
            Base64.getEncoder().encodeToString(publicKey), http)
        try {
            try {
                installer.check("", listOf("arm64-v8a"))
                fail("Consent required")
            } catch (_: IllegalArgumentException) { }
            assertEquals(0, server.requestCount)
            val release = installer.check(MING_LITE_NOTICE_VERSION, listOf("arm64-v8a"))
            assertEquals("Checking must not download components", 0, downloads.get())
            assertNull(installer.activeRootfs())
            installer.install(release, MING_LITE_NOTICE_VERSION) { }
            val installed = installer.activeRootfs()
            assertNotNull(installed)
            assertTrue(installed!!.resolve("usr/bin/node").canExecute())
            assertEquals(1, downloads.get())
            channel = manifest("0.1.1-preview")
            try {
                installer.install(release, MING_LITE_NOTICE_VERSION) { }
                fail("Changed channel must be rechecked")
            } catch (error: IllegalArgumentException) { assertTrue(error.message!!.contains("清单已变化")) }
            assertEquals(1, downloads.get())
            val newer = installer.check(MING_LITE_NOTICE_VERSION, listOf("arm64-v8a"))
            corrupt = true
            try {
                installer.install(newer, MING_LITE_NOTICE_VERSION) { }
                fail("Corrupt download must fail")
            } catch (error: IllegalArgumentException) { assertTrue(error.message!!.contains("校验失败")) }
            assertEquals(installed, installer.activeRootfs())
            assertEquals("0.1.0-preview", installer.installedVersion())
            assertFalse(directory.listFiles()!!.any { it.name.startsWith("download-") || it.name.startsWith("staging-") })
        } finally {
            server.shutdown()
            MingLiteInstaller.removeTemporaryTree(directory)
        }
    }
}
