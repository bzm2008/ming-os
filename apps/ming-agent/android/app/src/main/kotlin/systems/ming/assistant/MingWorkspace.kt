package systems.ming.assistant

import org.json.JSONArray
import org.json.JSONObject

internal data class WorkspaceFeedUnit(
    val id: String,
    val title: String,
    val summary: String,
    val content: String,
    val read: Boolean,
    val saved: Boolean,
    val reaction: String?,
    val sources: List<WorkspaceFeedSource>
)

internal data class WorkspaceFeedSource(val title: String, val url: String)

internal data class WorkspaceEdition(
    val id: String,
    val title: String,
    val date: String,
    val status: String,
    val units: List<WorkspaceFeedUnit>
) {
    val unitCount: Int get() = units.size
}

internal data class WorkspaceEntry(
    val id: String,
    val title: String,
    val summary: String,
    val status: String,
    val date: String = "",
    val steps: List<WorkspaceGoalStep> = emptyList()
)

internal data class WorkspaceGoalStep(val id: String, val title: String, val status: String)

internal data class WorkspaceResource(
    val id: String,
    val title: String,
    val summary: String,
    val type: String,
    val status: String,
    val pinned: Boolean,
    val file: MingFile? = null,
    val sessionId: String? = null
)

internal data class WorkspaceActionState(
    val id: String,
    val action: String,
    val status: String,
    val error: String
)

internal data class WorkspaceSnapshot(
    val relayOnline: Boolean,
    val editions: List<WorkspaceEdition>,
    val ideas: List<WorkspaceEntry>,
    val goals: List<WorkspaceEntry>,
    val resources: List<WorkspaceResource>,
    val actions: List<WorkspaceActionState>
) {
    companion object {
        fun fromJson(value: JSONObject): WorkspaceSnapshot {
            val feed = value.optJSONObject("feed") ?: JSONObject()
            val editions = feed.optJSONArray("editions").objects().mapNotNull { edition ->
                val id = edition.safeText("id") ?: return@mapNotNull null
                WorkspaceEdition(
                    id = id,
                    title = edition.safeText("title") ?: "未命名资讯",
                    date = edition.safeText("localDate") ?: edition.safeText("createdAt") ?: "",
                    status = edition.safeText("status") ?: "",
                    units = edition.optJSONArray("units").objects().mapNotNull { unit ->
                        val unitId = unit.safeText("id") ?: return@mapNotNull null
                        WorkspaceFeedUnit(
                            id = unitId,
                            title = unit.safeText("title") ?: "未命名内容",
                            summary = unit.safeText("summary") ?: "",
                            content = unit.optString("content").takeUnless { unit.isNull("content") }.orEmpty(),
                            read = unit.has("readAt") && !unit.isNull("readAt"),
                            saved = unit.optBoolean("saved"),
                            reaction = unit.safeText("reaction"),
                            sources = unit.optJSONArray("sources").objects().mapNotNull { source ->
                                val title = source.safeText("title") ?: return@mapNotNull null
                                val url = source.safeText("url") ?: return@mapNotNull null
                                val parsed = runCatching { java.net.URI(url) }.getOrNull()
                                if (parsed?.scheme != "https" || parsed.host.isNullOrBlank() || parsed.userInfo != null) null
                                else WorkspaceFeedSource(title, parsed.toString())
                            }
                        )
                    }
                )
            }
            return WorkspaceSnapshot(
                relayOnline = value.optBoolean("relayOnline"),
                editions = editions,
                ideas = value.optJSONArray("ideas").entries(::parseEntry),
                goals = value.optJSONArray("goals").entries { item ->
                    parseEntry(item, item.safeText("dueAt") ?: item.safeText("updatedAt") ?: "")
                },
                resources = value.optJSONArray("resources").entries { item ->
                    val id = item.safeText("id") ?: return@entries null
                    WorkspaceResource(
                        id = id,
                        title = item.safeText("title") ?: "未命名资源",
                        summary = item.safeText("summary") ?: "",
                        type = item.safeText("type") ?: "",
                        status = item.safeText("status") ?: "",
                        pinned = item.optBoolean("pinned"),
                        file = MingFile.parse(item.optJSONObject("attachment")),
                        sessionId = item.safeText("sourceSessionId")?.takeIf(imId::matches)
                    )
                },
                actions = value.optJSONArray("actions").entries { item ->
                    val id = item.safeText("id") ?: return@entries null
                    WorkspaceActionState(
                        id = id,
                        action = item.safeText("action") ?: "",
                        status = item.safeText("status") ?: "queued",
                        error = item.safeText("error") ?: ""
                    )
                }
            )
        }

        private fun parseEntry(item: JSONObject, date: String = ""): WorkspaceEntry? {
            val id = item.safeText("id") ?: return null
            return WorkspaceEntry(
                id = id,
                title = item.safeText("title") ?: "未命名项目",
                summary = item.safeText("summary") ?: "",
                status = item.safeText("status") ?: "",
                date = date,
                steps = item.optJSONArray("steps").objects().mapNotNull { step ->
                    val stepId = step.safeText("id") ?: return@mapNotNull null
                    val title = step.safeText("title") ?: return@mapNotNull null
                    WorkspaceGoalStep(stepId, title, step.safeText("status") ?: "pending")
                }
            )
        }

        private fun JSONArray?.objects(): List<JSONObject> = buildList {
            if (this@objects == null) return@buildList
            for (index in 0 until length()) optJSONObject(index)?.let(::add)
        }

        private inline fun <T> JSONArray?.entries(parse: (JSONObject) -> T?): List<T> = buildList {
            if (this@entries == null) return@buildList
            for (index in 0 until length()) {
                this@entries.optJSONObject(index)?.let(parse)?.let(::add)
            }
        }
    }
}

internal object WorkspaceActionRequest {
    private val supportedActions = setOf(
        "feed.prompt", "feed.generate", "feed.read", "feed.react",
        "idea.accept", "idea.dismiss", "resource.pin", "resource.save", "goal.confirm", "goal.dismiss", "goal.step"
    )

    fun toJson(action: String, payload: JSONObject, requestId: String): JSONObject {
        require(action in supportedActions)
        require(imId.matches(requestId))
        return JSONObject().put("client_msg_id", requestId).put("action", action).put("payload", payload)
    }
}

private fun JSONObject.safeText(key: String): String? = optString(key).takeIf {
    it.isNotBlank() && it != "null" && it.length <= 4000 && it.none(Char::isISOControl)
}
