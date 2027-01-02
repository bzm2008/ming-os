package systems.ming.assistant

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.util.AtomicFile
import kotlinx.coroutines.*
import okhttp3.Call
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.util.Base64
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/** Explicit local transport. SCA bearer stays in the Android process. */
internal class MingLiteClient(context: Context, identity: String, private val token: () -> String?,
    private val listener: MingImClient.Listener,
    private val approve: (String, Long, (Boolean) -> Unit) -> Unit,
    private val modelUrl: String = "https://sca-hub.cn/api/dev-api/software-auto/v1/chat/completions"
) : MingChatClient {
    override val sessionId = "lite-main"
    private val runtime = MingLiteRuntime(context)
    private val account = java.security.MessageDigest.getInstance("SHA-256")
        .digest(identity.toByteArray()).joinToString("") { "%02x".format(it) }
    private val file = AtomicFile(File(context.noBackupFilesDir, "ming-lite-chat-$account.json"))
    private val main = Handler(Looper.getMainLooper())
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val http = OkHttpClient.Builder().followRedirects(false).callTimeout(130, TimeUnit.SECONDS).build()
    private val calls = ConcurrentHashMap<String, Call>()
    private val history = mutableListOf<MingMessage>()
    @Volatile private var process: Process? = null
    private var writer: java.io.BufferedWriter? = null
    @Volatile private var closed = false
    @Volatile private var ready = false
    @Volatile private var starting = false
    private var currentRun: String? = null
    private var currentText = ""
    private var replying = false
    private var modelFailure: String? = null
    private var sequence = 0L
    private var historyLoaded = false
    @Volatile private var stopRequested = false
    private val persistPartial = Runnable { saveAsync() }
    override val isRunning: Boolean get() = currentRun != null
    override val pendingMessages: List<PendingMessage> get() = emptyList()

    override fun connectionDetails() = "执行位置　手机本机 · Ming OS Lite\n模型服务　SCA\n文件位置　应用私有工作区\n远程对话保存在原主机"

    override fun connect() {
        if (closed || process != null || starting) return
        listener.onState("正在启动 Ming OS Lite…")
        starting = true
        // All history I/O is serialized across client recreation, including close-time flushes.
        historyIo.execute {
            try {
                val values = try { JSONArray(file.readFully().decodeToString()) }
                    catch (_: java.io.FileNotFoundException) { JSONArray() }
                val rows = (0 until values.length()).map { index ->
                    val value = values.getJSONObject(index)
                    MingMessage(value.getLong("seq"), value.getString("id"), value.getString("sender"),
                        value.getString("text"), null)
                }
                post {
                    history.clear()
                    history.addAll(rows)
                    historyLoaded = true
                    sequence = rows.maxOfOrNull { it.seq } ?: 0L
                    history.forEach(listener::onMessage)
                    startWorker()
                }
            } catch (_: Exception) {
                post { starting = false; listener.onError("本机对话历史读取失败，请保留应用数据后重试") }
            }
        }
    }

    private fun startWorker() {
        scope.launch {
            try {
                val child = runtime.start(listOf("/usr/bin/node", "/opt/ming-agent/bin/lite.mjs"), account)
                if (closed) { child.destroy(); return@launch }
                process = child
                writer = child.outputStream.bufferedWriter()
                launch {
                    try {
                        child.errorStream.bufferedReader().useLines { lines -> lines.forEach { /* Drain separately from protocol. */ } }
                    } catch (_: IOException) { /* Closing a process interrupts the blocking stream read. */ }
                }
                child.inputStream.bufferedReader().useLines { lines ->
                    for (line in lines) {
                        if (line.length > 3 * 1024 * 1024) throw IOException("本机事件超出限制")
                        handle(JSONObject(line))
                    }
                }
                val code = child.waitFor()
                if (!closed) post { listener.onError("本机引擎已退出（$code），请重新连接。") }
            } catch (_: Exception) {
                if (!closed) post { listener.onError("无法启动本机引擎，请检查组件并重新连接。") }
            } finally {
                process?.destroy()
                process = null
                writer = null
                ready = false
                starting = false
                if (!closed) post { finishRun("本机运行已中断") }
            }
        }
    }

    private fun handle(value: JSONObject) {
        when (value.optString("kind")) {
            "ready" -> post { ready = true; listener.onState("手机本机已连接 · Ming OS Lite") }
            "text" -> post {
                val run = currentRun ?: return@post
                if (!replying) listener.onRunState(run, true, "正在回复")
                replying = true
                currentText += value.getString("text")
                val row = MingMessage(++sequence, run, "assistant", currentText, null)
                history.removeAll { it.id == run }
                history.add(row)
                main.removeCallbacks(persistPartial)
                main.postDelayed(persistPartial, 250)
                listener.onMessage(row)
            }
            "end" -> post {
                val detail = modelFailure ?: value.optString("detail")
                finishRun(when (value.optString("status")) { "failed" -> detail.ifBlank { "本机请求失败" }; "stopped" -> "已停止"; else -> "已完成" })
                if (value.optString("status") == "failed") listener.onError(detail.ifBlank { "本机请求失败" })
            }
            "tool" -> post {
                val run = currentRun ?: return@post
                replying = false
                listener.onRunState(run, true, toolProgress(value.optString("toolName"), value.optString("status")))
            }
            "approval" -> post {
                val run = currentRun ?: return@post
                listener.onRunState(run, true, "等待你确认保存文件")
                val request = value.getString("requestId")
                approve(value.getString("path"), value.getLong("size")) { allowed ->
                    if (!closed && currentRun != null) scope.launch {
                        send(JSONObject().put("type", "approval-result").put("requestId", request).put("allowed", allowed))
                    }
                }
            }
            "model-request" -> scope.launch { forwardModel(value) }
            "model-cancel" -> calls.remove(value.getString("requestId"))?.cancel()
        }
    }

    private fun forwardModel(value: JSONObject) {
        val id = value.getString("requestId")
        try {
            val bearer = token()?.takeIf(MingScaClient::isBearer) ?: throw ScaLoginExpired()
            val requestId = UUID.randomUUID().toString()
            val body = value.getJSONObject("body")
            body.put("metadata", (body.optJSONObject("metadata") ?: JSONObject()).put("request_id", requestId))
            val request = Request.Builder().url(modelUrl).header("Authorization", "Bearer $bearer")
                .header("X-Request-ID", requestId).header("Idempotency-Key", requestId)
                .post(body.toString().toRequestBody("application/json".toMediaType())).build()
            val call = http.newCall(request)
            synchronized(this) {
                if (closed || stopRequested) return
                calls[id] = call
            }
            call.execute().use { response ->
                val contentType = response.header("Content-Type").orEmpty()
                if (!Regex("^(application/json|text/event-stream)(;.*)?$", RegexOption.IGNORE_CASE).matches(contentType)) {
                    throw IOException("模型服务返回格式无效")
                }
                send(JSONObject().put("type", "model-start").put("requestId", id).put("status", response.code).put("contentType", contentType))
                if (!response.isSuccessful) post {
                    val error = MingScaClient.mapScaHttpError(response.code, null, true)
                    if (error is ScaLoginExpired) listener.onLoginExpired()
                    else {
                        modelFailure = error?.message ?: "SCA 模型服务返回 HTTP ${response.code}"
                        listener.onError(requireNotNull(modelFailure))
                    }
                }
                val body = response.body ?: throw IOException("模型响应为空")
                var total = 0L
                body.byteStream().use { stream ->
                    val bytes = ByteArray(16 * 1024)
                    while (true) {
                        val count = stream.read(bytes)
                        if (count < 0) break
                        total += count
                        if (total > 16 * 1024 * 1024) throw IOException("模型响应超出限制")
                        send(JSONObject().put("type", "model-data").put("requestId", id)
                            .put("data", Base64.getEncoder().encodeToString(bytes.copyOf(count))))
                    }
                }
                send(JSONObject().put("type", "model-end").put("requestId", id))
            }
        } catch (error: Exception) {
            if (error is ScaLoginExpired) post { listener.onLoginExpired() }
            if (!closed) runCatching { send(JSONObject().put("type", "model-end").put("requestId", id).put("error", true)) }
        } finally { calls.remove(id) }
    }

    @Synchronized private fun send(value: JSONObject) {
        val output = writer ?: throw IOException("本机引擎未连接")
        output.write(value.toString()); output.newLine(); output.flush()
    }

    override fun sendText(text: String, modelId: String, files: List<MingFile>, queued: Boolean, policy: String?): String? {
        if (!ready || closed) { listener.onError("请等待本机引擎连接"); return null }
        if (isRunning) { listener.onError("请等待本轮完成，或先停止生成"); return null }
        if (files.isNotEmpty()) { listener.onError("请在远程模式发送云端附件"); return null }
        val body = text.trim()
        if (body.isEmpty() || body.length > 16000) return null
        val id = UUID.randomUUID().toString()
        val run = UUID.randomUUID().toString()
        val row = MingMessage(++sequence, id, "user", body, id)
        history.add(row)
        currentRun = run
        stopRequested = false
        modelFailure = null
        currentText = ""
        listener.onMessage(row)
        replying = false
        listener.onRunState(run, true, "收到，我先在本机看看")
        saveAsync {
            if (!closed) scope.launch {
                try {
                    synchronized(this@MingLiteClient) {
                        if (stopRequested) post { finishRun("已停止") }
                        else {
                            val effort = policy?.let { JSONObject(it).optJSONObject("main")?.optString("effort", "auto") }
                            send(JSONObject().put("type", "prompt").put("text", body).put("model", modelId)
                                .put("effort", effort ?: "auto"))
                        }
                    }
                }
                catch (_: Exception) { post { finishRun("消息未送达本机引擎"); listener.onError("消息未送达，请重新连接后核对历史。") } }
            }
        }
        return id
    }

    private fun saveAsync(afterSave: (() -> Unit)? = null) {
        if (!historyLoaded) return
        val values = JSONArray(history.map { row -> JSONObject().put("seq", row.seq).put("id", row.id)
            .put("sender", row.sender).put("text", row.text) }).toString().toByteArray()
        historyIo.execute {
            try {
                val output = file.startWrite()
                try { output.write(values); file.finishWrite(output) }
                catch (error: Exception) { file.failWrite(output); throw error }
                afterSave?.invoke()
            } catch (_: Exception) {
                post {
                    if (afterSave != null) finishRun("消息未保存")
                    listener.onError("无法保存本机消息，请检查存储空间并保留当前对话。")
                }
            }
        }
    }
    private fun finishRun(label: String) {
        main.removeCallbacks(persistPartial)
        saveAsync()
        val run = currentRun
        currentRun = null
        listener.onRunState(run, false, label)
    }
    override fun stop() {
        if (!isRunning || closed) return
        synchronized(this) { stopRequested = true }
        calls.values.forEach(Call::cancel)
        listener.onRunState(currentRun, true, "正在停止，已收到的文字会保留")
        scope.launch { runCatching { send(JSONObject().put("type", "abort")) } }
    }
    override fun close() {
        main.removeCallbacks(persistPartial)
        saveAsync()
        synchronized(this) {
            closed = true
            calls.values.forEach(Call::cancel)
        }
        process?.destroy()
        scope.cancel()
        ready = false
        currentRun = null
    }
    override fun retry(id: String, sendNow: Boolean) { listener.onError("请核对本机历史后手动重试") }
    override fun withdraw(id: String): PendingMessage? = null
    override fun clearPending() {}
    private fun post(action: () -> Unit) { main.post { if (!closed) action() } }

    companion object {
        private val historyIo = Executors.newSingleThreadExecutor { task ->
            Thread(task, "ming-lite-history").apply { isDaemon = true }
        }
    }
}
