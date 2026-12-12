package systems.ming.assistant

import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.UUID
import kotlin.math.min

data class MingMessage(
    val seq: Long,
    val id: String,
    val sender: String,
    val text: String,
    val clientMessageId: String?,
    val files: List<MingFile> = emptyList()
)

data class MingSession(val id: String, val title: String)

/** User chat transport. Runtime events describe the desktop's execution. */
internal class MingImClient(
    val sessionId: String,
    private val getAccess: suspend () -> ImAccess,
    private val onInvalidTicket: (ImAccess) -> Unit,
    private val listener: Listener
) {
    interface Listener {
        fun onState(state: String)
        fun onMessage(message: MingMessage)
        fun onError(message: String)
        fun onLoginExpired()
        fun onMessageRejected(id: String, text: String, reason: String)
        fun onRunState(runId: String?, running: Boolean, label: String) {}
        /** Main-session welcome and `hosts` broadcasts carry {defaultHostId, hosts}. */
        fun onHosts(value: JSONObject) {}
        fun onPresence() {}
    }

    private val http = OkHttpClient.Builder().followRedirects(false).build()
    private val main = Handler(Looper.getMainLooper())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val conversation = MingConversation()
    private val pending = linkedMapOf<String, JSONObject>()
    private val buffered = mutableListOf<JSONObject>()
    private var socket: WebSocket? = null
    private var closedByUser = false
    private var authenticated = false
    private var recovering = false
    private var generation = 0
    private var reconnectDelay = 500L
    private var lastSeq = 0L
    private var activeRunId: String? = null
    companion object {
        const val ONLINE = "运行主机在线"
        const val WAITING = "已连接云端 · 等待运行主机"
    }

    private val reconnect = Runnable { if (!closedByUser) connect() }
    private val renew = Runnable { if (!closedByUser) connect() }

    fun connect() {
        if (closedByUser) return
        main.removeCallbacks(reconnect)
        main.removeCallbacks(renew)
        val current = ++generation
        authenticated = false
        socket?.cancel()
        socket = null
        listener.onState("连接中")
        scope.launch {
            try {
                val access = getAccess()
                if (!closedByUser && current == generation) openSocket(access, current)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: ScaLoginExpired) {
                if (!closedByUser && current == generation) listener.onLoginExpired()
            } catch (error: Exception) {
                if (!closedByUser && current == generation) {
                    listener.onError(error.message ?: "连接暂时不可用，正在重试")
                    scheduleReconnect()
                }
            }
        }
    }

    private fun openSocket(access: ImAccess, current: Int) {
        val url = access.hub.resolve("/ws")!!.newBuilder()
            .addQueryParameter("session", sessionId)
            .addQueryParameter("token", access.token)
            .build()
        val request = Request.Builder().url(url).header("Authorization", "Bearer ${access.token}").build()
        access.expiresAt?.let { main.postDelayed(renew, (it - SystemClock.elapsedRealtime() - 30_000).coerceAtLeast(1000)) }
        socket = http.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) = main.post {
                if (current != generation || closedByUser) return@post
                webSocket.send(JSONObject().apply {
                    put("type", "hello")
                    put("token", access.token)
                    put("since_seq", lastSeq)
                }.toString())
            }.let { Unit }

            override fun onMessage(webSocket: WebSocket, text: String) = main.post {
                if (current != generation || closedByUser) return@post
                try { handle(JSONObject(text), access, current) }
                catch (_: Exception) { listener.onError("收到的会话事件格式无效") }
            }.let { Unit }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = main.post {
                if (current != generation || closedByUser) return@post
                if (response?.code == 401 || response?.code == 403) ticketRejected(access)
                else scheduleReconnect()
            }.let { Unit }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(code, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = main.post {
                if (current != generation || closedByUser) return@post
                if (code == 4401) ticketRejected(access) else scheduleReconnect()
            }.let { Unit }
        })
    }

    fun close() {
        closedByUser = true
        generation++
        authenticated = false
        main.removeCallbacks(reconnect)
        main.removeCallbacks(renew)
        scope.cancel()
        http.dispatcher.cancelAll()
        socket?.close(1000, "client closed")
        socket = null
        listener.onState("已断开")
    }

    fun sendText(text: String, modelId: String = "auto", files: List<MingFile> = emptyList()): String? {
        val body = text.trim().ifEmpty { if (files.isEmpty()) "" else "请查看这些附件。" }
        if (body.isEmpty()) return null
        if (body.length > 16_000) {
            listener.onError("消息过长，请分开发送")
            return null
        }
        val clientMessageId = UUID.randomUUID().toString()
        pending[clientMessageId] = JSONObject().apply {
            put("type", "msg")
            put("client_msg_id", clientMessageId)
            put("kind", "text")
            put("body", body)
            if (modelId.isNotBlank() && modelId != "auto") put("model_id", modelId)
            if (files.isNotEmpty()) put("attachments", JSONArray(files.map { it.id }))
        }
        flushPending()
        return clientMessageId
    }

    fun stop() {
        if (!authenticated) {
            listener.onError("连接恢复后可以停止运行")
            return
        }
        val value = JSONObject().put("type", "stop").put("client_msg_id", UUID.randomUUID().toString())
        activeRunId?.let { value.put("run_id", it) }
        if (socket?.send(value.toString()) != true) listener.onError("停止请求尚未送达")
        else listener.onRunState(activeRunId, true, "已发送停止请求…")
    }

    private fun handle(value: JSONObject, access: ImAccess, current: Int) {
        when (value.optString("type")) {
            "welcome" -> {
                authenticated = true
                reconnectDelay = 500L
                recovering = true
                buffered.clear()
                fetchHistory(lastSeq, access, current)
                if (value.has("hosts")) listener.onHosts(value)
                listener.onState(if (value.optBoolean("relay_online")) ONLINE else WAITING)
                flushPending()
            }
            "msg", "runtime" -> if (recovering) buffered.add(value) else acceptMessage(value)
            "presence" -> {
                listener.onState(if (value.optString("state") == "online") ONLINE else WAITING)
                listener.onPresence()
            }
            "hosts" -> listener.onHosts(value)
            "error" -> {
                val reason = value.optString("message", "服务端错误")
                val id = value.optString("client_msg_id")
                val rejected = if (value.optString("code") in setOf("host_unavailable", "invalid_attachment")) pending.remove(id) else null
                if (rejected != null) listener.onMessageRejected(id, rejected.getString("body"), reason)
                else listener.onError(reason)
            }
        }
    }

    private fun acceptMessage(value: JSONObject) {
        if (value.optString("session_id", sessionId) != sessionId) return
        val seq = value.optLong("seq", -1)
        if (!conversation.accept(seq)) return
        lastSeq = maxOf(lastSeq, seq)
        val clientId = value.optString("client_msg_id").takeUnless { it.isBlank() || it == "null" }
        clientId?.let { pending.remove(it) }
        val body = value.optJSONObject("body")
        val event = value.optJSONObject("event") ?: body?.optJSONObject("event")
        if (value.optString("kind") == "runtime" || value.optString("type") == "runtime") {
            if (event != null) acceptRuntime(seq, event)
            return
        }
        val text = body?.optString("text") ?: value.optString("body")
        if (text.isBlank()) return
        val sender = value.optJSONObject("sender")?.optString("kind", "assistant") ?: "assistant"
        listener.onMessage(MingMessage(seq, clientId ?: value.optString("msg_id"), sender, text, clientId,
            MingFile.parseList(body?.optJSONArray("attachments"))))
    }

    private fun acceptRuntime(seq: Long, event: JSONObject) {
        val runId = event.optString("runId")
        val kind = event.optString("kind")
        when (kind) {
            "user" -> {
                val clientId = event.optString("clientMsgId").takeUnless { it.isBlank() || it == "null" }
                clientId?.let { pending.remove(it) }
                listener.onMessage(MingMessage(seq, clientId ?: event.optString("messageId", "user-$seq"), "user", event.optString("text"), clientId,
                    MingFile.parseList(event.optJSONArray("attachments"))))
            }
            "file" -> MingFile.parse(event.optJSONObject("attachment"))?.let {
                listener.onMessage(MingMessage(seq, "file-$seq", "assistant", "", null, listOf(it)))
            }
            "text" -> {
                val text = conversation.append(runId, event.optString("text")) ?: return
                listener.onMessage(MingMessage(seq, "run-$runId", "assistant", text, null))
                updateRun(runId, true, "正在回复")
            }
            "end" -> {
                conversation.finish(runId)
                val status = event.optString("status")
                val label = when (status) {
                    "failed" -> "执行失败，可查看已收到的回复"
                    "cancelled", "stopped" -> "已停止，已保留收到的回复"
                    else -> "已完成"
                }
                updateRun(runId, false, label)
            }
            "tool", "task", "approval" -> {
                if (conversation.isFinished(runId)) return
                val label = when (kind) {
                    "approval" -> when (event.optString("status")) {
                        "allowed" -> "电脑已批准"
                        "denied" -> "电脑已拒绝"
                        "timeout" -> "授权已超时"
                        else -> "等待电脑上的授权确认"
                    }
                    "tool" -> event.optString("title", event.optString("toolName", "正在执行"))
                    "task" -> event.optString("title", "正在执行")
                    else -> "正在执行"
                }
                updateRun(runId, true, label)
            }
            "note" -> listener.onMessage(MingMessage(seq, "note-$seq", "assistant", event.optString("text"), null))
        }
    }

    private fun updateRun(runId: String, running: Boolean, label: String) {
        if (running) activeRunId = runId
        else if (activeRunId == runId) activeRunId = null
        listener.onRunState(activeRunId, activeRunId != null, label)
    }

    private fun fetchHistory(after: Long, access: ImAccess, current: Int) {
        val url = access.hub.resolve("/api/history")!!.newBuilder().addQueryParameter("session", sessionId)
            .addQueryParameter("after", after.toString()).addQueryParameter("limit", "200").build()
        val request = Request.Builder().url(url).header("Authorization", "Bearer ${access.token}").build()
        http.newCall(request).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) = main.post {
                if (!closedByUser && current == generation) historyFailed()
            }.let { Unit }
            override fun onResponse(call: Call, response: Response) {
                response.use {
                    val page = try {
                        if (!it.isSuccessful) throw IOException()
                        val raw = it.body?.string() ?: "[]"
                        if (raw.trimStart().startsWith("{")) JSONObject(raw) else JSONObject().put("messages", JSONArray(raw))
                    } catch (_: Exception) { null }
                    main.post {
                        if (closedByUser || current != generation) return@post
                        if (it.code == 401 || it.code == 403) { ticketRejected(access); return@post }
                        if (page == null) { historyFailed(); return@post }
                        val items = page.optJSONArray("messages") ?: JSONArray()
                        for (index in 0 until items.length()) acceptMessage(items.getJSONObject(index))
                        val next = page.optLong("next_seq", lastSeq)
                        if (page.optBoolean("has_more") && next > after) fetchHistory(next, access, current)
                        else {
                            recovering = false
                            buffered.sortedBy { row -> row.optLong("seq") }.forEach(::acceptMessage)
                            buffered.clear()
                        }
                    }
                }
            }
        })
    }

    private fun historyFailed() {
        listener.onError("历史消息补齐失败，正在重连")
        // Retain the cursor so a retry recovers every earlier delta before live events.
        socket?.cancel()
        scheduleReconnect()
    }

    private fun flushPending() {
        if (!authenticated) {
            if (pending.isNotEmpty()) listener.onState("消息等待连接恢复")
            return
        }
        for (value in pending.values) if (socket?.send(value.toString()) != true) break
    }

    private fun ticketRejected(access: ImAccess) {
        if (access.expiresAt == null) {
            listener.onLoginExpired()
            return
        }
        onInvalidTicket(access)
        generation++
        socket?.cancel()
        scheduleReconnect()
    }

    private fun scheduleReconnect() {
        if (closedByUser) return
        authenticated = false
        main.removeCallbacks(reconnect)
        main.removeCallbacks(renew)
        listener.onState("等待重连，已收到的回复已保留")
        val delay = reconnectDelay
        reconnectDelay = min(reconnectDelay * 2, 15_000L)
        main.postDelayed(reconnect, delay)
    }
}
