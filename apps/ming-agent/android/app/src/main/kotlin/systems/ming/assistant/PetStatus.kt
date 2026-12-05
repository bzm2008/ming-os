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
