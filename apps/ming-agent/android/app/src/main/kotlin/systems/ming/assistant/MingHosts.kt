package systems.ming.assistant

import org.json.JSONObject

/** One registered runtime host from the Worker's GET /api/hosts. */
internal data class MingHost(val id: String, val official: Boolean, val online: Boolean, val lastSeenAt: String)

internal enum class HostAvailability { UNKNOWN, OK, UNSUPPORTED, OFFLINE }

/** Routing state of the main conversation. Never reports a host online unless the Worker said so. */
internal data class MingHostState(
    val availability: HostAvailability = HostAvailability.UNKNOWN,
    val defaultHostId: String? = null,
    val hosts: List<MingHost> = emptyList()
) {
    /** Only the user's own registered desktops are selectable; cloud hosts have no supply yet. */
    val desktops: List<MingHost> get() = hosts.filter { !it.official }

    val defaultHost: MingHost? get() = desktops.firstOrNull { it.id == defaultHostId }

    /** Offline/legacy states keep the existing queue-and-retry behaviour; the Worker rejects wrong-host sends. */
    val canSendMain: Boolean get() = availability != HostAvailability.OK || defaultHost?.online == true

    fun label(host: MingHost): String = if (host.official) {
        val officials = hosts.filter { it.official }
        if (officials.size > 1) "官方 VPS ${officials.indexOf(host) + 1}" else "官方 VPS"
    } else "桌面 ${host.id.take(6)}"

    fun summary(): String = when (availability) {
        HostAvailability.UNKNOWN -> "正在读取运行主机…"
        HostAvailability.UNSUPPORTED -> "云端服务未提供主机列表（旧版），由桌面主机自动接收"
        HostAvailability.OFFLINE -> "运行主机状态未确认，消息会在连接恢复后发送"
        HostAvailability.OK -> defaultHost?.let {
            if (it.online) "已连接${label(it)} · 在线" else "${label(it)} 离线，请打开该电脑或在设置里选择另一台"
        } ?: if (desktops.isEmpty()) "还没有登记的桌面电脑，请在桌面登录同一 SCA 账户" else "请在设置里选择要连接的桌面电脑"
    }

    fun withAvailability(next: HostAvailability) = copy(availability = next)

    companion object {
        const val CLOUD_HOST_PLACEHOLDER = "云主机，敬请期待"

        fun parse(value: JSONObject): MingHostState {
            val items = value.optJSONArray("hosts")
            val hosts = (0 until (items?.length() ?: 0)).mapNotNull { index ->
                val item = items?.optJSONObject(index) ?: return@mapNotNull null
                val id = item.optString("id").takeIf(imId::matches) ?: return@mapNotNull null
                MingHost(id, item.optString("kind") == "official-vps", item.optBoolean("online", false),
                    item.optString("lastSeenAt"))
            }.take(50)
            val defaultHostId = if (value.isNull("defaultHostId")) null
                else value.optString("defaultHostId").takeIf(imId::matches)
            return MingHostState(HostAvailability.OK, defaultHostId, hosts)
        }
    }
}

/**
 * Picks the conversation model from the backend catalog. Free plans default to the free model instead of auto;
 * paid plans keep auto and any explicit available choice. A legacy auto-only catalog stays on auto.
 */
internal fun defaultModelId(models: List<ScaModel>, current: String, freePlan: Boolean): String {
    val ids = models.filter { it.available }.map { it.id }
    if (current in ids && !(freePlan && current == "auto" && "free" in ids)) return current
    if ((freePlan || "auto" !in ids) && "free" in ids) return "free"
    return if ("auto" in ids) "auto" else ids.firstOrNull() ?: "auto"
}
