package systems.ming.assistant

import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

internal enum class DeliveryState(val label: String) {
    WAITING("等待发送"), SENT("已发送 · 等待确认"), ACCEPTED("主机待接收"), QUEUED("本轮结束后发送"), FAILED("发送失败，点击处理")
}

internal data class PendingMessage(
    val id: String,
    val text: String,
    val modelId: String,
    val files: List<MingFile>,
    val hostId: String?,
    val state: DeliveryState,
    val reason: String = "",
    val policy: String? = null
) {
    fun envelope() = JSONObject().apply {
        put("type", "msg")
        put("kind", "text")
        put("client_msg_id", id)
        put("body", text)
        if (modelId.isNotBlank() && modelId != "auto") put("model_id", modelId)
        if (policy != null) put("model_policy", JSONObject(policy))
        if (hostId != null) put("expected_host_id", hostId)
        if (files.isNotEmpty()) put("attachments", JSONArray(files.map { it.id }))
    }
}

/** Persists before exposing mutations. IDs and destinations survive process death. */
internal class MingOutbox(raw: String?, private val save: (String) -> Unit) {
    private var entries = decode(raw)
    val items: List<PendingMessage> get() = entries.toList()

    fun add(text: String, model: String, files: List<MingFile>, host: String?, queued: Boolean, policy: String? = null): PendingMessage {
        require(text.isNotBlank() && text.length <= 16_000)
        require(files.size <= 5 && files.map { it.id }.distinct().size == files.size)
        require(host == null || imId.matches(host))
        require(entries.size < 20) { "待发送消息已满，请先处理已有消息" }
        val entry = PendingMessage(UUID.randomUUID().toString(), text, model, files.toList(), host,
            if (queued) DeliveryState.QUEUED else DeliveryState.WAITING, policy = policy)
        commit(entries + entry)
        return entry
    }

    fun mark(id: String, state: DeliveryState, reason: String = "") {
        val next = entries.map { if (it.id == id) it.copy(state = state, reason = reason) else it }
        if (next != entries) commit(next)
    }

    fun remove(id: String): PendingMessage? {
        val entry = entries.firstOrNull { it.id == id } ?: return null
        commit(entries.filterNot { it.id == id })
        return entry
    }

    fun clear() = commit(emptyList())

    private fun commit(next: List<PendingMessage>) {
        save(JSONArray(next.map { entry -> entry.envelope().apply {
            put("state", entry.state.name)
            put("reason", entry.reason)
            put("files", JSONArray(entry.files.map { file -> JSONObject().apply {
                put("id", file.id)
                put("name", file.name)
                put("mimeType", file.mimeType)
                put("size", file.size)
                file.hostId?.let { put("hostId", it) }
            } }))
        } }).toString())
        entries = next
    }

    companion object {
        private fun decode(raw: String?): List<PendingMessage> {
            if (raw == null) return emptyList()
            val values = JSONArray(raw)
            require(values.length() <= 20) { "待发送记录无效" }
            return (0 until values.length()).map { index ->
                val value = values.getJSONObject(index)
                val id = value.getString("client_msg_id")
                val text = value.getString("body")
                require(imId.matches(id) && text.isNotBlank() && text.length <= 16_000)
                val files = value.getJSONArray("files")
                val attachments = MingFile.parseList(files)
                require(attachments.size == files.length()) { "待发送附件记录无效" }
                val host = if (value.has("expected_host_id")) value.getString("expected_host_id") else null
                require(host == null || imId.matches(host)) { "待发送主机记录无效" }
                PendingMessage(id, text, value.optString("model_id", "auto"), attachments,
                    host,
                    DeliveryState.valueOf(value.getString("state")), value.optString("reason"),
                    value.optJSONObject("model_policy")?.toString())
            }.also { require(it.map(PendingMessage::id).distinct().size == it.size) }
        }
    }
}
