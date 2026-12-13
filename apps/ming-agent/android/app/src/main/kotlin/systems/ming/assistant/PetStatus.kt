package systems.ming.assistant

internal enum class PetPhase {
    IDLE,
    THINKING,
    WORKING,
    WAITING,
    COMPLETED,
    FAILED,
    OFFLINE
}

internal fun petPhaseForStatus(status: String): PetPhase {
    val value = status.trim().lowercase()
    return when {
        value.isEmpty() -> PetPhase.IDLE
        listOf("失败", "拒绝", "超时", "failed", "denied", "timeout").any(value::contains) -> PetPhase.FAILED
        listOf("等待", "授权", "确认", "waiting", "approval").any(value::contains) -> PetPhase.WAITING
        listOf("离线", "断开", "不可达", "暂不可用", "offline", "disconnected").any(value::contains) -> PetPhase.OFFLINE
        listOf("完成", "已停止", "completed", "stopped", "cancelled").any(value::contains) -> PetPhase.COMPLETED
        listOf("思考", "thinking").any(value::contains) -> PetPhase.THINKING
        listOf("正在", "执行", "回复", "连接中", "working", "running").any(value::contains) -> PetPhase.WORKING
        else -> PetPhase.IDLE
    }
}

private val petTools = listOf(
    "organize" to Regex("resource|library|archive|organize|collection|资源|归档|整理|收藏"),
    "document" to Regex("pdf|word|excel|ppt|spreadsheet|presentation|document|docx|xlsx|文档|表格|幻灯片"),
    "image" to Regex("image|illustrat|draw|paint|图像|图片|绘图|画画"),
    "video" to Regex("video|movie|clip|record|拍摄|视频|影片"),
    "research" to Regex("search|browse|fetch|research|搜索|浏览|检索")
)

internal fun petActionForStatus(status: String): String {
    val phase = petPhaseForStatus(status)
    if (phase != PetPhase.WORKING && phase != PetPhase.THINKING) return phase.name.lowercase()
    val value = status.lowercase()
    return petTools.firstOrNull { it.second.containsMatchIn(value) }?.first ?: phase.name.lowercase()
}
