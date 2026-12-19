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
import java.util.concurrent.TimeUnit
import kotlin.math.min

data class MingMessage(
    val seq: Long,
    val id: String,
    val sender: String,
    val text: String,
    val clientMessageId: String?,
    val files: List<MingFile> = emptyList(),
    val replay: Boolean = false
)

data class MingSession(val id: String, val title: String)

/** User chat transport. Runtime events describe the desktop's execution. */
internal class MingImClient(
    override val sessionId: String,
    private val getAccess: suspend () -> ImAccess,
    private val onInvalidTicket: (ImAccess) -> Unit,
    private val outbox: MingOutbox,
    private val listener: Listener
) : MingChatClient {
    interface Listener {
        fun onState(state: String)
        fun onMessage(message: MingMessage)
        fun onError(message: String)
        fun onLoginExpired()
        fun onRunState(runId: String?, running: Boolean, label: String) {}
        /** Main-session welcome and `hosts` broadcasts carry {defaultHostId, hosts}. */
        fun onHosts(value: JSONObject) {}
        fun onPresence() {}
        fun onOutbox(items: List<PendingMessage>) {}
    }

    private val http = OkHttpClient.Builder().followRedirects(false)
        .pingInterval(25, TimeUnit.SECONDS).build()
    private val main = Handler(Looper.getMainLooper())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val conversation = MingConversation()
    private val sentThisConnection = mutableSetOf<String>()
    private var selectedHost: String? = null
    private var hostKnown = sessionId != "main"
    private var hostOnline = false
    private var connectedHub = ""
    private var reconnectCount = 0
    private var lastSyncAt: Long? = null
    private var phase = "未连接"
    override val isRunning: Boolean get() = activeRunId != null || outbox.items.any { it.state == DeliveryState.ACCEPTED }
    override val pendingMessages: List<PendingMessage> get() = outbox.items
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
    private val readyDeadline = Runnable {
        if (!closedByUser && !authenticated) {
            listener.onError("连接握手超时，正在重试")
            scheduleReconnect()
        }
    }

    override fun connectionDetails(): String = buildString {
        append("连接状态　$phase\n")
        append("通信路径　HTTPS / WebSocket 云端中继\n")
        if (connectedHub.isNotBlank()) append("中继站点　$connectedHub\n")
        append("当前会话　$sessionId\n")
        append("已同步序号　$lastSeq\n")
        append("重连次数　$reconnectCount\n")
        append("待处理消息　${outbox.items.size}\n")
        lastSyncAt?.let { append("最近同步　${java.text.DateFormat.getTimeInstance().format(java.util.Date(it))}\n") }
        append("执行位置　远程主机")
    }

    private fun publishOutbox() {
        listener.onOutbox(outbox.items)
    }

    override fun withdraw(id: String): PendingMessage? {
        val entry = outbox.items.firstOrNull { it.id == id && it.state != DeliveryState.SENT && it.state != DeliveryState.ACCEPTED } ?: return null
        outbox.remove(id)
        publishOutbox()
        return entry
    }

    override fun retry(id: String, sendNow: Boolean) {
        val entry = outbox.items.firstOrNull { it.id == id } ?: return
        if (entry.state == DeliveryState.SENT || entry.state == DeliveryState.ACCEPTED) {
            connect() // Reconcile history before retrying an uncertain send with its original ID.
            return
        }
        outbox.mark(id, if (isRunning && !sendNow) DeliveryState.QUEUED else DeliveryState.WAITING)
        publishOutbox()
        flushPending()
    }

    override fun clearPending() {
        outbox.clear()
        publishOutbox()
    }

    override fun updateHost(state: MingHostState) {
        if (sessionId != "main") return
        hostKnown = state.availability == HostAvailability.OK || state.availability == HostAvailability.UNSUPPORTED
        selectedHost = state.defaultHostId
        hostOnline = state.availability == HostAvailability.UNSUPPORTED || state.defaultHost?.online == true
        flushPending()
    }

    override fun connect() {
        if (closedByUser) return
        main.removeCallbacks(reconnect)
        main.removeCallbacks(renew)
        main.removeCallbacks(readyDeadline)
        val current = ++generation
        authenticated = false
        socket?.cancel()
        socket = null
        phase = "连接中"
        listener.onState(phase)
        outbox.items.forEach { entry ->
            listener.onMessage(MingMessage(0, entry.id, "user", entry.text, entry.id, entry.files, replay = true))
        }
        publishOutbox()
        main.postDelayed(readyDeadline, 15_000)
        scope.launch {
            try {
                val access = getAccess()
                if (!closedByUser && current == generation) openSocket(access, current)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: ScaLoginExpired) {
                if (!closedByUser && current == generation) {
                    main.removeCallbacks(readyDeadline)
                    main.removeCallbacks(renew)
                    listener.onLoginExpired()
                }
            } catch (error: Exception) {
                if (!closedByUser && current == generation) {
                    listener.onError(error.message ?: "连接暂时不可用，正在重试")
                    scheduleReconnect()
                }
            }
        }
    }

    private fun openSocket(access: ImAccess, current: Int) {
        connectedHub = access.hub.host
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
                if (code == 4401 || code == 4403) ticketRejected(access) else scheduleReconnect()
            }.let { Unit }
        })
    }

    override fun close() {
        closedByUser = true
        generation++
        authenticated = false
        main.removeCallbacks(reconnect)
        main.removeCallbacks(renew)
        main.removeCallbacks(readyDeadline)
        scope.cancel()
        http.dispatcher.cancelAll()
        socket?.close(1000, "client closed")
        socket = null
        listener.onState("已断开")
    }

    override fun sendText(text: String, modelId: String, files: List<MingFile>,
                 queued: Boolean, policy: String?): String? {
        val body = text.trim().ifEmpty { if (files.isEmpty()) "" else "请查看这些附件。" }
        if (body.isEmpty()) return null
        if (body.length > 16_000) {
            listener.onError("消息过长，请分开发送")
            return null
        }
        if (sessionId == "main" && !hostKnown) {
            listener.onError("请等待运行主机状态确认后发送，输入内容已保留")
            return null
        }
        return try {
            val host = files.firstOrNull()?.hostId ?: selectedHost.takeIf { sessionId == "main" }
            require(files.all { it.hostId == host }) { "附件属于不同主机，请分开发送" }
            val entry = outbox.add(body, modelId, files, host, queued, policy)
            listener.onMessage(MingMessage(0, entry.id, "user", body, entry.id, files))
            publishOutbox()
            flushPending()
            entry.id
        } catch (error: Exception) {
            listener.onError(error.message ?: "无法保存待发送消息，请重试")
            null
        }
    }

    override fun stop() {
        if (!authenticated || recovering) {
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
                main.removeCallbacks(readyDeadline)
                sentThisConnection.clear()
                phase = "正在恢复历史"
                listener.onState(phase)
                reconnectDelay = 500L
                recovering = true
                buffered.clear()
                fetchHistory(lastSeq, access, current)
                hostOnline = value.optBoolean("relay_online")
                if (value.has("hosts")) {
                    updateHost(MingHostState.parse(value))
                    listener.onHosts(value)
                } else hostKnown = true
            }
            "msg", "runtime" -> if (recovering) {
                if (buffered.size >= 2000) historyFailed() else buffered.add(value)
            } else acceptMessage(value)
            "presence" -> {
                hostOnline = value.optString("state") == "online"
                if (!recovering) {
                    phase = if (hostOnline) ONLINE else WAITING
                    listener.onState(phase)
                    flushPending()
                }
                listener.onPresence()
            }
            "hosts" -> {
                updateHost(MingHostState.parse(value))
                listener.onHosts(value)
                if (!recovering) {
                    phase = if (hostOnline) ONLINE else WAITING
                    listener.onState(phase)
                }
            }
            "error" -> {
                val reason = value.optString("message", "服务端错误")
                val id = value.optString("client_msg_id")
                val rejected = outbox.items.firstOrNull { it.id == id }
                if (rejected != null) {
                    outbox.mark(id, DeliveryState.FAILED, reason)
                    publishOutbox()
                    listener.onError(reason)
                } else listener.onError(reason)
            }
        }
    }

    private fun acceptMessage(value: JSONObject, replay: Boolean = false) {
        if (value.optString("session_id", sessionId) != sessionId) return
        val seq = value.optLong("seq", -1)
        if (seq <= 0) return
        val clientId = value.optString("client_msg_id").takeUnless { it.isBlank() || it == "null" }
        clientId?.let { id ->
            if (outbox.items.any { it.id == id }) {
                outbox.mark(id, DeliveryState.ACCEPTED)
                publishOutbox()
            }
        }
        val eventClientId = value.optJSONObject("event")?.optString("clientMsgId")
            ?: value.optJSONObject("body")?.optJSONObject("event")?.optString("clientMsgId")
        eventClientId?.let { if (outbox.remove(it) != null) publishOutbox() }
        if (!conversation.accept(seq)) return
        lastSeq = maxOf(lastSeq, seq)
        if (activeRunId == null && outbox.items.any { it.state == DeliveryState.ACCEPTED }) {
            listener.onRunState(null, true, "云端已收取，等待主机接收")
        }
        val body = value.optJSONObject("body")
        val event = value.optJSONObject("event") ?: body?.optJSONObject("event")
        if (value.optString("kind") == "runtime" || value.optString("type") == "runtime") {
            if (event != null) acceptRuntime(seq, event, replay)
            return
        }
        val text = body?.optString("text") ?: value.optString("body")
        if (text.isBlank() && MingFile.parseList(body?.optJSONArray("attachments")).isEmpty()) return
        val sender = value.optJSONObject("sender")?.optString("kind", "assistant") ?: "assistant"
        listener.onMessage(MingMessage(seq, clientId ?: value.optString("msg_id"), sender, text, clientId,
            MingFile.parseList(body?.optJSONArray("attachments")), replay))
    }

    private fun acceptRuntime(seq: Long, event: JSONObject, replay: Boolean) {
        val runId = event.optString("runId")
        val kind = event.optString("kind")
        when (kind) {
            "user", "start" -> {
                if (kind == "user") {
                    val clientId = event.optString("clientMsgId").takeUnless { it.isBlank() || it == "null" }
                    listener.onMessage(MingMessage(seq, clientId ?: event.optString("messageId", "user-$seq"), "user",
                        event.optString("text"), clientId, MingFile.parseList(event.optJSONArray("attachments")), replay))
                }
                if (conversation.isFinished(runId)) return
                if (event.optString("status") == "queued") {
                    if (activeRunId == null) listener.onRunState(null, isRunning, "已排队，等待主机处理")
                } else {
                    updateRun(runId, true, when {
                        replay -> "正在思考"
                        event.optBoolean("hasFiles") || (event.optJSONArray("attachments")?.length() ?: 0) > 0 -> "收到，我先读一下附件"
                        else -> "收到，我先看看你的问题"
                    })
                }
            }
            "file" -> MingFile.parse(event.optJSONObject("attachment"))?.let {
                listener.onMessage(MingMessage(seq, "file-$seq", "assistant", "", null, listOf(it), replay))
            }
            "text" -> {
                val text = conversation.append(runId, event.optString("text")) ?: return
                listener.onMessage(MingMessage(seq, "run-$runId", "assistant", text, null, replay = replay))
                updateRun(runId, true, "正在回复")
            }
            "end" -> {
                conversation.finish(runId)
                val status = event.optString("status")
                val label = when (status) {
                    "failed" -> event.optString("detail").takeIf { it.startsWith("目标提案已保存") }
                        ?.let { "回复失败，目标提案已保存，请到「目标」查看" } ?: "执行失败，可查看已收到的回复"
                    "cancelled", "stopped" -> "已停止，已保留收到的回复"
                    else -> "已完成"
                }
                updateRun(runId, false, label)
                flushPending()
            }
            "tool", "task", "approval" -> {
                if (conversation.isFinished(runId)) return
                val label = when (kind) {
                    "approval" -> when (event.optString("status")) {
                        "allowed" -> "已允许，正在继续执行"
                        "denied", "timeout" -> "正在整理结果"
                        else -> "等待电脑上的授权确认"
                    }
                    "tool" -> toolProgress(event.optString("toolName"), event.optString("status"), event.has("goalId"))
                    "task" -> when {
                        event.optString("status") != "running" -> "正在整理结果"
                        event.optString("taskGroup") == "queue" -> "正在思考"
                        else -> "正在执行任务"
                    }
                    else -> "正在执行"
                }
                if (event.optString("status") != "queued") updateRun(runId, true, label)
            }
            "note" -> listener.onMessage(MingMessage(seq, "note-$seq", "assistant", event.optString("text"), null, replay = replay))
        }
    }

    private fun updateRun(runId: String, running: Boolean, label: String) {
        if (running) activeRunId = runId
        else if (activeRunId == runId) activeRunId = null
        else if (activeRunId != null) return
        val waitingForHost = activeRunId == null && isRunning
        listener.onRunState(activeRunId, isRunning, if (waitingForHost) "云端已收取，等待主机接收" else label)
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
                        try {
                            val items = page.optJSONArray("messages") ?: JSONArray()
                            for (index in 0 until items.length()) acceptMessage(items.getJSONObject(index), replay = true)
                            val next = page.optLong("next_seq", lastSeq)
                            if (page.optBoolean("has_more")) {
                                if (next <= after) throw IOException("历史分页游标无效")
                                fetchHistory(next, access, current)
                            } else {
                                buffered.sortedBy { row -> row.optLong("seq") }.forEach { acceptMessage(it) }
                                buffered.clear()
                                recovering = false
                                lastSyncAt = System.currentTimeMillis()
                                phase = if (hostOnline) ONLINE else WAITING
                                listener.onState(phase)
                                publishOutbox()
                                flushPending()
                            }
                        } catch (_: Exception) {
                            historyFailed()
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
        try {
            sendPending()
        } catch (_: Exception) {
            listener.onError("无法保存发送状态，请检查设备存储后重试")
        }
    }

    private fun sendPending() {
        if (!authenticated || recovering || !hostKnown || !hostOnline) return
        val pending = outbox.items
        // Only release one queued turn. Later queued turns wait for its runtime end.
        val queued = if (!isRunning && pending.none { it.state == DeliveryState.SENT || it.state == DeliveryState.WAITING })
            pending.firstOrNull { it.state == DeliveryState.QUEUED } else null
        if (queued != null) outbox.mark(queued.id, DeliveryState.WAITING)
        for (entry in outbox.items) {
            if (entry.state !in setOf(DeliveryState.WAITING, DeliveryState.SENT) || entry.id in sentThisConnection) continue
            if (sessionId == "main" && entry.hostId != selectedHost) {
                outbox.mark(entry.id, DeliveryState.FAILED, "运行主机已变更，请切回原主机后重试")
                continue
            }
            // Persist uncertainty before writing to the socket. A restart reuses the same request ID.
            outbox.mark(entry.id, DeliveryState.SENT)
            if (socket?.send(entry.envelope().toString()) != true) {
                scheduleReconnect()
                break
            }
            sentThisConnection.add(entry.id)
        }
        publishOutbox()
    }

    private fun ticketRejected(access: ImAccess) {
        if (access.expiresAt == null) {
            main.removeCallbacks(readyDeadline)
            main.removeCallbacks(renew)
            authenticated = false
            generation++
            socket?.cancel()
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
        generation++
        socket?.cancel()
        socket = null
        reconnectCount++
        main.removeCallbacks(reconnect)
        main.removeCallbacks(renew)
        main.removeCallbacks(readyDeadline)
        phase = "等待重连，已收到的回复已保留"
        listener.onState(phase)
        val delay = reconnectDelay
        reconnectDelay = min(reconnectDelay * 2, 15_000L)
        main.postDelayed(reconnect, delay)
    }
}
