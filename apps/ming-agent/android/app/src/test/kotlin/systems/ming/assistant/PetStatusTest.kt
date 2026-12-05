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
}
