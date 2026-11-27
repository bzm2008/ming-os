package systems.ming.assistant

/** Session-local state shared by WebSocket delivery and paginated history. */
internal class MingConversation {
    private val runs = mutableMapOf<String, StringBuilder>()
    private val ended = mutableSetOf<String>()
    private val seen = mutableSetOf<Long>()

    fun accept(sequence: Long): Boolean = sequence > 0 && seen.add(sequence)

    fun append(runId: String, delta: String): String? {
        if (runId.isBlank() || runId in ended) return null
        return runs.getOrPut(runId) { StringBuilder() }.append(delta).toString()
    }

    fun finish(runId: String) {
        if (runId.isNotBlank()) ended.add(runId)
    }

    fun isFinished(runId: String): Boolean = runId in ended
}
