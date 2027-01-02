package systems.ming.assistant

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

@RunWith(AndroidJUnit4::class)
class MingImRecoveryTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val server = MockWebServer()
    private val sent = LinkedBlockingQueue<JSONObject>()
    private val changes = LinkedBlockingQueue<String>()
    private val states = LinkedBlockingQueue<String>()
    private var client: MingImClient? = null
    @Volatile private var peer: WebSocket? = null

    private fun onMain(action: () -> Unit) = instrumentation.runOnMainSync(action)

    private fun start(history: List<JSONObject>, outbox: MingOutbox, selectedHost: String = "desktop-a") {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when (request.requestUrl?.encodedPath) {
                "/ws" -> MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: okhttp3.Response) { peer = webSocket }
                    override fun onMessage(webSocket: WebSocket, text: String) {
                        val value = JSONObject(text)
                        if (value.optString("type") == "hello") webSocket.send(JSONObject().apply {
                            put("type", "welcome")
                            put("relay_online", true)
                            put("defaultHostId", selectedHost)
                            put("hosts", JSONArray().put(JSONObject().put("id", selectedHost).put("kind", "desktop").put("online", true)))
                        }.toString()) else sent.offer(value)
                    }
                })
                "/api/history" -> MockResponse().setBody(JSONObject().put("messages", JSONArray(history))
                    .put("has_more", false).toString()).setBodyDelay(300, TimeUnit.MILLISECONDS)
                else -> MockResponse().setResponseCode(404)
            }
        }
        server.start()
        val access = ImAccess(server.url("/"), "isolated-test")
        onMain {
            client = MingImClient("main", { access }, {}, outbox,
                object : MingImClient.Listener {
                    override fun onState(state: String) { states.offer(state) }
                    override fun onMessage(message: MingMessage) { changes.offer(message.text) }
                    override fun onError(message: String) { changes.offer("ERROR:$message") }
                    override fun onLoginExpired() { changes.offer("EXPIRED") }
                })
            client!!.connect()
        }
    }

    private fun awaitOnline() {
        val observed = mutableListOf<String>()
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10)
        while (System.nanoTime() < deadline) {
            val state = states.poll(100, TimeUnit.MILLISECONDS)
            if (state == MingImClient.ONLINE) return
            if (state != null) observed.add(state)
        }
        fail("Client did not complete history recovery: states=$observed events=$changes requests=${server.requestCount}")
    }

    private fun runtime(seq: Long, kind: String, text: String = "") = JSONObject().apply {
        put("type", "runtime")
        put("seq", seq)
        put("session_id", "main")
        put("event", JSONObject().put("runId", "run-a").put("kind", kind).put("text", text).put("status", "completed"))
    }

    @After
    fun cleanup() {
        onMain { client?.close() }
        peer?.close(1000, "test complete")
        server.shutdown()
    }

    @Test
    fun recoversHistoryBeforeRetryAndRecognizesAnAlreadyAcceptedRequest() {
        var disk: String? = null
        val original = MingOutbox(null) { disk = it }
        val entry = original.add("已提交的问题", "auto", emptyList(), "desktop-a", false)
        original.mark(entry.id, DeliveryState.SENT)
        val restored = MingOutbox(disk) {}
        val accepted = JSONObject().put("seq", 1).put("type", "msg").put("session_id", "main")
            .put("client_msg_id", entry.id).put("sender", JSONObject().put("kind", "user"))
            .put("body", JSONObject().put("text", entry.text))
        start(listOf(accepted), restored)
        awaitOnline()
        assertNull("An acknowledged request was resent", sent.poll(600, TimeUnit.MILLISECONDS))
        onMain { assertEquals(DeliveryState.ACCEPTED, restored.items.single().state) }
    }

    @Test
    fun queuedTurnWaitsForRuntimeEndAndDuplicateChineseChunksAreNotAppendedTwice() {
        val outbox = MingOutbox(null) {}
        val entry = outbox.add("下一件事", "auto", emptyList(), "desktop-a", true)
        start(listOf(runtime(1, "text", "你")), outbox)
        awaitOnline()
        assertNull(sent.poll(300, TimeUnit.MILLISECONDS))
        peer!!.send(runtime(2, "text", "好").toString())
        peer!!.send(runtime(2, "text", "好").toString())
        peer!!.send(runtime(3, "end").toString())
        val submitted = sent.poll(5, TimeUnit.SECONDS) ?: error("Queued message was not released")
        assertEquals(entry.id, submitted.getString("client_msg_id"))
        assertEquals("desktop-a", submitted.getString("expected_host_id"))
        val texts = mutableListOf<String>()
        changes.drainTo(texts)
        assertTrue(texts.contains("你好"))
        assertFalse(texts.contains("你好好"))
        assertNull("Queue released the same message twice", sent.poll(300, TimeUnit.MILLISECONDS))
    }

    @Test
    fun restoredMessageIsNotRedirectedWhenTheDefaultHostChanged() {
        val outbox = MingOutbox(null) {}
        outbox.add("原来给桌面的任务", "auto", emptyList(), "desktop-a", false)
        start(emptyList(), outbox, selectedHost = "desktop-b")
        awaitOnline()
        assertNull(sent.poll(400, TimeUnit.MILLISECONDS))
        onMain {
            assertEquals(DeliveryState.FAILED, outbox.items.single().state)
            assertTrue(outbox.items.single().reason.contains("主机已变更"))
        }
    }

    @Test
    fun reconnectRetriesAnUncertainSendWithItsOriginalId() {
        val outbox = MingOutbox(null) {}
        val entry = outbox.add("可能已经送达", "auto", emptyList(), "desktop-a", false)
        start(emptyList(), outbox)
        awaitOnline()
        assertEquals(entry.id, sent.poll(5, TimeUnit.SECONDS)?.getString("client_msg_id"))
        peer!!.close(1001, "test reconnect")
        awaitOnline()
        assertEquals(entry.id, sent.poll(5, TimeUnit.SECONDS)?.getString("client_msg_id"))
    }
    @Test
    fun hubAcknowledgementDoesNotReleaseTheNextTurnBeforeTheHostStarts() {
        val outbox = MingOutbox(null) {}
        val entry = outbox.add("第一项", "auto", emptyList(), "desktop-a", false)
        val next = outbox.add("第二项", "auto", emptyList(), "desktop-a", true)
        val accepted = JSONObject().put("seq", 1).put("type", "msg").put("session_id", "main")
            .put("client_msg_id", entry.id).put("sender", JSONObject().put("kind", "user"))
            .put("body", JSONObject().put("text", entry.text))
        start(listOf(accepted), outbox)
        awaitOnline()
        assertNull(sent.poll(300, TimeUnit.MILLISECONDS))
        peer!!.send(runtime(2, "user", entry.text).apply {
            getJSONObject("event").put("clientMsgId", entry.id)
        }.toString())
        assertNull(sent.poll(300, TimeUnit.MILLISECONDS))
        peer!!.send(runtime(3, "end").toString())
        assertEquals(next.id, sent.poll(5, TimeUnit.SECONDS)?.getString("client_msg_id"))
    }

}
