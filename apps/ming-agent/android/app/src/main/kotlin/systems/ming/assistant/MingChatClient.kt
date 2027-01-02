package systems.ming.assistant

internal interface MingChatClient {
    val sessionId: String
    val isRunning: Boolean
    val pendingMessages: List<PendingMessage>
    fun connectionDetails(): String
    fun connect()
    fun close()
    fun sendText(text: String, modelId: String = "auto", files: List<MingFile> = emptyList(), queued: Boolean = false, policy: String? = null): String?
    fun stop()
    fun retry(id: String, sendNow: Boolean = false)
    fun withdraw(id: String): PendingMessage?
    fun clearPending()
    fun updateHost(state: MingHostState) {}
}
