package systems.ming.assistant

import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException

class MingOutboxTest {
    @Test
    fun restoresUncertainSendWithTheSameRequestModelHostAndAttachments() {
        var disk: String? = null
        val outbox = MingOutbox(null) { disk = it }
        val file = MingFile("dd153035-c236-46b5-97dd-af1e68b942b1", "报告.pdf", "application/pdf", 123, "desktop-a")
        val entry = outbox.add("请阅读这份报告", "paid-model", listOf(file), "desktop-a", false)
        outbox.mark(entry.id, DeliveryState.SENT)
        val restored = MingOutbox(disk) {}.items.single()
        assertEquals(entry.copy(state = DeliveryState.SENT), restored)
        assertEquals(entry.id, restored.envelope().getString("client_msg_id"))
        assertEquals("desktop-a", restored.envelope().getString("expected_host_id"))
        assertEquals(file.id, restored.envelope().getJSONArray("attachments").getString(0))
        assertFalse(restored.envelope().has("token"))
    }

    @Test
    fun queuedDelegationSettingsSurviveRestart() {
        var disk: String? = null
        val outbox = MingOutbox(null) { disk = it }
        val policy = """{"main":{"model":"auto"},"child":{"effort":"medium"},"grandchild":{"effort":"high"}}"""
        outbox.add("检查这份报告", "auto", emptyList(), "desktop-a", true, policy)
        val settings = MingOutbox(disk) {}.items.single().envelope().getJSONObject("model_policy")
        assertEquals("auto", settings.getJSONObject("main").getString("model"))
        assertEquals("medium", settings.getJSONObject("child").getString("effort"))
        assertEquals("high", settings.getJSONObject("grandchild").getString("effort"))
    }

    @Test
    fun queueWithdrawalAndAcknowledgementSurviveRestart() {
        var disk: String? = null
        val outbox = MingOutbox(null) { disk = it }
        val queued = outbox.add("下一轮再做", "auto", emptyList(), "desktop-a", true)
        val unknown = outbox.add("等待核对", "auto", emptyList(), "desktop-a", false)
        outbox.mark(unknown.id, DeliveryState.SENT)
        assertEquals(DeliveryState.QUEUED, MingOutbox(disk) {}.items.first().state)
        assertEquals(queued, outbox.remove(queued.id))
        assertEquals(unknown.id, MingOutbox(disk) {}.items.single().id)
        outbox.remove(unknown.id)
        assertTrue(MingOutbox(disk) {}.items.isEmpty())
    }

    @Test
    fun writeFailureNeverExposesAnUnpersistedSendOrDeletesPendingContent() {
        var failing = false
        val outbox = MingOutbox(null) { if (failing) throw IOException("disk full") }
        val entry = outbox.add("不能丢失", "auto", emptyList(), "desktop-a", false)
        failing = true
        assertThrows(IOException::class.java) { outbox.mark(entry.id, DeliveryState.SENT) }
        assertEquals(entry, outbox.items.single())
        assertThrows(IOException::class.java) { outbox.remove(entry.id) }
        assertEquals(entry, outbox.items.single())
    }

    @Test
    fun corruptedAttachmentCannotBeSilentlyDroppedAndSentAsTextOnly() {
        var disk: String? = null
        val outbox = MingOutbox(null) { disk = it }
        outbox.add("有附件", "auto", emptyList(), "desktop-a", false)
        val data = JSONArray(disk)
        data.getJSONObject(0).put("files", JSONArray("[{\"id\":\"invalid\"}]"))
        assertThrows(IllegalArgumentException::class.java) { MingOutbox(data.toString()) {} }
    }
}
