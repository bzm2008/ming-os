package systems.ming.assistant

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.MockResponse
import org.json.JSONArray

/** Opt-in test using the real built Debian/Node/Pi archive, never a binary fixture. */
@RunWith(AndroidJUnit4::class)
class MingLiteRuntimeTest {
    @Test
    fun realLinuxNodeAndPiStartUnderAndroidAppUid() = runBlocking {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val archivePath = InstrumentationRegistry.getArguments().getString("mingLiteArchive")
        assumeTrue("Real runtime archive was not supplied", archivePath != null)
        val archive = File(requireNotNull(archivePath))
        val report = JSONObject(File(archive.parentFile, "build-report.json").readText())
        val platform = report.getJSONObject("platforms").getJSONObject("arm64-v8a")
        val digest = MessageDigest.getInstance("SHA-256")
        archive.inputStream().use { stream ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val count = stream.read(buffer)
                if (count < 0) break
                digest.update(buffer, 0, count)
            }
        }
        assertEquals(platform.getString("sha256"), digest.digest().joinToString("") { "%02x".format(it) })
        val context = instrumentation.targetContext
        val directory = File(context.noBackupFilesDir, "ming-os-lite").apply { mkdirs() }
        val stage = File(directory, "staging-${UUID.randomUUID()}").apply { mkdirs() }
        try {
            MingLiteInstaller.extract(archive, stage, platform.getLong("unpackedSize"))
            MingLiteInstaller.activate(directory, stage, MingLiteRelease(report.getString("version"),
                "arm64-v8a", "https://example.invalid/test-only.zip".toHttpUrl(), archive.length(),
                platform.getLong("unpackedSize"), platform.getString("sha256")))
            val runtime = MingLiteRuntime(context)
            assertTrue("Runtime unavailable, native=${File(context.applicationInfo.nativeLibraryDir).list()?.toList()}, rootfs=${MingLiteInstaller(directory).activeRootfs()}", runtime.available)
            val probe = JSONObject(runtime.probe())
            assertEquals("linux", probe.getString("platform"))
            assertEquals("arm64", probe.getString("arch"))
            assertEquals("v22.19.0", probe.getString("node"))
            assertTrue(probe.getString("os").contains("ID=ming-os-lite"))
            val process = runtime.start(listOf("/usr/bin/node", "--input-type=module", "-e",
                "const pi=await import('/opt/ming-agent/node_modules/@earendil-works/pi-coding-agent/dist/index.js'); console.log(typeof pi.createAgentSession);"), "0".repeat(64))
            val errors = StringBuilder()
            val drain = Thread { process.errorStream.bufferedReader().useLines { lines ->
                lines.forEach { if (errors.length < 8192) errors.appendLine(it) }
            } }.apply { start() }
            try {
                assertTrue("Pi import timed out", process.waitFor(60, java.util.concurrent.TimeUnit.SECONDS))
                drain.join(1000)
                assertEquals(errors.toString(), 0, process.exitValue())
                assertEquals("function", process.inputStream.bufferedReader().readText().trim())
            } finally { process.destroy() }
            actualClientToolRoundTrip(context)
        } finally { MingLiteInstaller.removeTemporaryTree(stage) }
    }

    private fun actualClientToolRoundTrip(context: android.content.Context) {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val server = MockWebServer()
        fun sse(chunks: List<JSONObject>): String = chunks.joinToString("") { chunk ->
            "data: ${JSONObject().put("id", "test").put("object", "chat.completion.chunk")
                .put("created", 0).put("model", "auto").put("choices", JSONArray().put(chunk))}\n\n"
        } + "data: [DONE]\n\n"
        fun chunk(delta: JSONObject, reason: String? = null) = JSONObject().put("index", 0).put("delta", delta)
            .apply { if (reason != null) put("finish_reason", reason) }
        val arguments = JSONObject().put("path", "phone-note.txt").put("content", "你好，Ming OS Lite").toString()
        val toolFunction = JSONObject().put("name", "write_file").put("arguments", arguments)
        val toolCall = JSONObject().put("index", 0).put("id", "write-1")
            .put("type", "function").put("function", toolFunction)
        val toolDelta = JSONObject().put("role", "assistant").put("tool_calls", JSONArray().put(toolCall))
        val firstResponse = sse(listOf(chunk(toolDelta), chunk(JSONObject(), "tool_calls")))
        server.enqueue(MockResponse().setHeader("Content-Type", "text/event-stream").setBody(firstResponse))
        server.enqueue(MockResponse().setHeader("Content-Type", "text/event-stream").setBody(sse(listOf(
            chunk(JSONObject().put("role", "assistant").put("content", "已在手机本机保存。")),
            chunk(JSONObject(), "stop")))))
        server.start()
        val events = LinkedBlockingQueue<String>()
        val replies = mutableListOf<MingMessage>()
        val identity = "isolated-lite-test-${UUID.randomUUID()}"
        fun newClient(owner: String) = MingLiteClient(context, owner, { "isolated-test-token" }, object : MingImClient.Listener {
            override fun onState(state: String) { events.offer(state) }
            override fun onMessage(message: MingMessage) {
                synchronized(replies) { replies.add(message) }
                if (message.sender == "assistant") events.offer("TEXT ${message.text}")
            }
            override fun onError(message: String) { events.offer("ERROR $message") }
            override fun onLoginExpired() { events.offer("EXPIRED") }
            override fun onRunState(runId: String?, running: Boolean, label: String) { if (!running) events.offer("DONE $label") }
        }, { path, size, decide ->
            assertEquals("phone-note.txt", path)
            assertTrue(size > 0)
            events.offer("APPROVED")
            decide(true)
        }, server.url("/v1/chat/completions").toString())
        var client = newClient(identity)
        fun await(prefix: String) {
            val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(60)
            val observed = mutableListOf<String>()
            while (System.nanoTime() < deadline) {
                val value = events.poll(100, TimeUnit.MILLISECONDS) ?: continue
                if (value.startsWith(prefix)) return
                observed.add(value)
                if (value.startsWith("ERROR")) fail(value)
            }
            fail("Expected $prefix, observed $observed")
        }
        try {
            instrumentation.runOnMainSync { client.connect() }
            await("手机本机已连接")
            instrumentation.runOnMainSync { assertNotNull(client.sendText("保存一份笔记", "auto", emptyList(), false)) }
            await("APPROVED")
            await("DONE 已完成")
            val first = server.takeRequest(5, TimeUnit.SECONDS)!!
            val second = server.takeRequest(5, TimeUnit.SECONDS)!!
            assertEquals("Bearer isolated-test-token", first.getHeader("Authorization"))
            assertNotEquals(first.getHeader("X-Request-ID"), second.getHeader("X-Request-ID"))
            assertEquals(first.getHeader("X-Request-ID"), first.getHeader("Idempotency-Key"))
            assertEquals(first.getHeader("Idempotency-Key"),
                JSONObject(first.body.readUtf8()).getJSONObject("metadata").getString("request_id"))
            val messages = JSONObject(second.body.readUtf8()).getJSONArray("messages")
            assertTrue((0 until messages.length()).any { index ->
                messages.getJSONObject(index).optString("role") == "tool" && messages.getJSONObject(index).optString("content").contains("已保存")
            })
            synchronized(replies) { assertTrue(replies.any { it.sender == "assistant" && it.text == "已在手机本机保存。" }) }
            val account = MessageDigest.getInstance("SHA-256").digest(identity.toByteArray()).joinToString("") { "%02x".format(it) }
            val work = File(context.noBackupFilesDir, "ming-os-lite/accounts/$account/workspace/phone-note.txt")
            assertEquals("你好，Ming OS Lite", work.readText())
            val guestState = File(context.noBackupFilesDir, "ming-os-lite/accounts/$account/state")
            for (file in guestState.walkTopDown().filter { it.isFile }) {
                assertFalse("SCA bearer must stay out of guest state", file.readText().contains("isolated-test-token"))
            }

            // Keep streaming until cancellation, after displaying real partial text.
            val partial = sse(listOf(chunk(JSONObject().put("role", "assistant").put("content", "已收到的部分"))))
                .replace("data: [DONE]\n\n", "") + ": waiting\n\n".repeat(2000)
            server.enqueue(MockResponse().setHeader("Content-Type", "text/event-stream")
                .setBody(partial).throttleBody(256, 100, TimeUnit.MILLISECONDS))
            instrumentation.runOnMainSync { assertNotNull(client.sendText("开始长回复")) }
            await("TEXT 已收到的部分")
            instrumentation.runOnMainSync { client.stop() }
            await("DONE 已停止")
            assertNotNull(server.takeRequest(5, TimeUnit.SECONDS))

            fun reply(text: String) = MockResponse().setHeader("Content-Type", "text/event-stream")
                .setBody(sse(listOf(chunk(JSONObject().put("role", "assistant").put("content", text)),
                    chunk(JSONObject(), "stop"))))
            server.enqueue(reply("停止后可继续。"))
            instrumentation.runOnMainSync { assertNotNull(client.sendText("继续")) }
            await("DONE 已完成")
            assertNotNull(server.takeRequest(5, TimeUnit.SECONDS))

            instrumentation.runOnMainSync { client.close() }
            events.clear()
            synchronized(replies) { replies.clear() }
            client = newClient(identity)
            instrumentation.runOnMainSync { client.connect() }
            await("手机本机已连接")
            synchronized(replies) {
                assertTrue(replies.any { it.text == "已收到的部分" })
                assertTrue(replies.any { it.text == "停止后可继续。" })
            }
            server.enqueue(reply("已恢复本机上下文。"))
            instrumentation.runOnMainSync { assertNotNull(client.sendText("刚才写了什么？")) }
            await("DONE 已完成")
            val resumed = JSONObject(server.takeRequest(5, TimeUnit.SECONDS)!!.body.readUtf8())
            assertTrue(resumed.getJSONArray("messages").toString().contains("phone-note.txt"))

            instrumentation.runOnMainSync { client.close() }
            events.clear()
            synchronized(replies) { replies.clear() }
            client = newClient("$identity-other-account")
            instrumentation.runOnMainSync { client.connect() }
            await("手机本机已连接")
            synchronized(replies) { assertTrue("Another account must not receive this history", replies.isEmpty()) }
            server.enqueue(reply("新的本机会话。"))
            instrumentation.runOnMainSync { assertNotNull(client.sendText("你好")) }
            await("DONE 已完成")
            val isolated = JSONObject(server.takeRequest(5, TimeUnit.SECONDS)!!.body.readUtf8())
            assertFalse(isolated.getJSONArray("messages").toString().contains("phone-note.txt"))
        } finally {
            instrumentation.runOnMainSync { client.close() }
            server.shutdown()
        }
    }
}
