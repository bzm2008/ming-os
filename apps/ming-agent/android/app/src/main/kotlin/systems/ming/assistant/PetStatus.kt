package systems.ming.assistant

internal enum class PetPhase {
    IDLE,
    ACKNOWLEDGED,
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
        value.isEmpty() || value.startsWith("已停止") -> PetPhase.IDLE
        value.startsWith("收到，") -> PetPhase.ACKNOWLEDGED
        value.startsWith("正在整理结果") || value.startsWith("目标提案已保存") -> PetPhase.THINKING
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
    "organize" to Regex("resource|library|archive|organize|collection|资源|归档|整理卡片|整理目标|目标提案已保存|收藏"),
    "document" to Regex("pdf|word|excel|ppt|spreadsheet|presentation|document|docx|xlsx|文档|表格|幻灯片"),
    "image" to Regex("image|illustrat|draw|paint|图像|图片|绘图|画画"),
    "video" to Regex("video|movie|clip|record|拍摄|视频|影片"),
    "research" to Regex("search|browse|fetch|research|搜索|浏览|检索|读取文件")
)

internal fun petActionForStatus(status: String): String {
    val phase = petPhaseForStatus(status)
    if (phase != PetPhase.WORKING && phase != PetPhase.THINKING) return phase.name.lowercase()
    val value = status.lowercase()
    return petTools.firstOrNull { it.second.containsMatchIn(value) }?.first ?: phase.name.lowercase()
}

internal fun toolProgress(tool: String, status: String, goalSaved: Boolean = false): String {
    if (tool == "propose_goal" && status == "completed" && goalSaved) return "目标提案已保存，正在整理说明"
    if (status != "running") return "正在整理结果"
    return when (tool) {
        "search_web" -> "正在联网搜索"
        "read", "read_file" -> "正在读取文件"
        "list_files" -> "正在查看文件目录"
        "write_file" -> "正在写入文件"
        "computer_use" -> "正在操作电脑"
        "delegate_task" -> "正在委派子代理"
        "propose_goal" -> "正在整理目标提案"
        "create_app" -> "正在创建小程序"
        "edit_app" -> "正在修改小程序"
        "create_pdf" -> "正在制作 PDF"
        "create_docx" -> "正在编写文档"
        "create_pptx" -> "正在制作幻灯片"
        "create_xlsx" -> "正在制作表格"
        else -> "正在执行 $tool".trim()
    }
}
