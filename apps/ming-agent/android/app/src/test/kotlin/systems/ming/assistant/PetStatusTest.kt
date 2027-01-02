package systems.ming.assistant

import org.junit.Assert.assertEquals
import org.junit.Test

class PetStatusTest {
    @Test
    fun mapsRuntimeAndConnectionStatesToPetPhases() {
        assertEquals(PetPhase.IDLE, petPhaseForStatus(""))
        assertEquals(PetPhase.THINKING, petPhaseForStatus("正在思考"))
        assertEquals(PetPhase.WORKING, petPhaseForStatus("正在回复"))
        assertEquals(PetPhase.WAITING, petPhaseForStatus("等待电脑上的授权确认"))
        assertEquals(PetPhase.COMPLETED, petPhaseForStatus("已完成"))
        assertEquals(PetPhase.FAILED, petPhaseForStatus("执行失败，可查看已收到的回复"))
        assertEquals(PetPhase.OFFLINE, petPhaseForStatus("运行主机离线"))
    }
    @Test
    fun selectsTaskAnimationWithoutOverridingFailedOrCompletedStates() {
        assertEquals("acknowledged", petActionForStatus("收到，我先看看你的问题"))
        assertEquals("thinking", petActionForStatus(toolProgress("search_web", "completed")))
        assertEquals("research", petActionForStatus(toolProgress("search_web", "running")))
        assertEquals("document", petActionForStatus(toolProgress("create_pdf", "running")))
        assertEquals("idle", petActionForStatus("已停止，已保留收到的回复"))
        assertEquals("document", petActionForStatus("正在编写 PDF"))
        assertEquals("organize", petActionForStatus("正在整理资源库"))
        assertEquals("organize", petActionForStatus(toolProgress("propose_goal", "completed", goalSaved = true)))
        assertEquals("thinking", petActionForStatus(toolProgress("propose_goal", "completed")))
        assertEquals("image", petActionForStatus("正在执行 ming_generate_image"))
        assertEquals("video", petActionForStatus("ming_video · running"))
        assertEquals("research", petActionForStatus("正在执行 search_web"))
        assertEquals("offline", petActionForStatus("主机已断开"))
        assertEquals("waiting", petActionForStatus("正在等待 PDF 确认"))
        assertEquals("failed", petActionForStatus("PDF 生成失败"))
        assertEquals("completed", petActionForStatus("文档已完成"))
    }
}
