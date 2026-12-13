package systems.ming.assistant

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.assertThrows
import org.junit.Test

class WorkspaceSnapshotTest {
    @Test
    fun parsesFeedIdeasGoalsAndResourcesFromHubSnapshot() {
        val snapshot = WorkspaceSnapshot.fromJson(JSONObject("""
            {
              "relayOnline": true,
              "feed": {"editions": [{"id":"ed1","title":"今日阅读","status":"completed","units":[{"id":"u1","content":"第一段\n\n第二段","sources":[{"title":"新闻来源","url":"https://news.example.test/story"}]}]}]},
              "ideas": [{"id":"idea1","title":"做一个记账本","summary":"整理家庭支出","status":"available"}],
              "goals": [{"id":"goal1","title":"每周复盘","summary":"周日整理账目","status":"proposed","dueAt":"2026-12-06T09:00:00Z","steps":[{"id":"step1","title":"汇总账单","status":"pending"}]}],
              "resources": [{"id":"res1","title":"记账小程序","summary":"已生成","type":"app","status":"ready","pinned":true}]
            }
        """))

        assertTrue(snapshot.relayOnline)
        assertEquals("今日阅读", snapshot.editions.single().title)
        assertEquals(1, snapshot.editions.single().unitCount)
        assertEquals("第一段\n\n第二段", snapshot.editions.single().units.single().content)
        assertEquals("新闻来源", snapshot.editions.single().units.single().sources.single().title)
        assertEquals("做一个记账本", snapshot.ideas.single().title)
        assertEquals("每周复盘", snapshot.goals.single().title)
        assertEquals("汇总账单", snapshot.goals.single().steps.single().title)
        assertEquals("记账小程序", snapshot.resources.single().title)
        assertTrue(snapshot.resources.single().pinned)
    }

    @Test
    fun ignoresNonHttpsFeedSourceUrls() {
        val snapshot = WorkspaceSnapshot.fromJson(JSONObject("""
            {"feed":{"editions":[{"id":"ed1","units":[{"id":"u1","sources":[
              {"title":"Unsafe","url":"javascript:alert(1)"},
              {"title":"Local","url":"https://user@example.test/story"}
            ]}]}]}}
        """))
        assertTrue(snapshot.editions.single().units.single().sources.isEmpty())
    }

    @Test
    fun missingCollectionsBecomeEmptyAndMalformedRowsAreIgnored() {
        val snapshot = WorkspaceSnapshot.fromJson(JSONObject("""
            {"feed":{},"ideas":[null,{"title":"缺少 id"}],"goals":"bad","resources":[{"id":"ok","title":"资源"}]}
        """))

        assertFalse(snapshot.relayOnline)
        assertTrue(snapshot.editions.isEmpty())
        assertTrue(snapshot.ideas.isEmpty())
        assertTrue(snapshot.goals.isEmpty())
        assertEquals(listOf("资源"), snapshot.resources.map { it.title })
    }

    @Test
    fun buildsHubWorkspaceActionEnvelopeWithStableRequestId() {
        val envelope = WorkspaceActionRequest.toJson(
            "idea.accept", JSONObject().put("id", "idea1").put("mode", "run"), "workspace-1"
        )

        assertEquals("workspace-1", envelope.getString("client_msg_id"))
        assertEquals("idea.accept", envelope.getString("action"))
        assertEquals("run", envelope.getJSONObject("payload").getString("mode"))
        assertThrows(IllegalArgumentException::class.java) {
            WorkspaceActionRequest.toJson("unsupported", JSONObject(), "workspace-2")
        }
    }

    @Test
    fun buildsGoalConfirmationAction() {
        val envelope = WorkspaceActionRequest.toJson("goal.confirm", JSONObject().put("id", "goal1"), "confirm-1")
        assertEquals("goal.confirm", envelope.getString("action"))
        val dismiss = WorkspaceActionRequest.toJson("goal.dismiss", JSONObject().put("id", "goal1"), "dismiss-1")
        assertEquals("goal.dismiss", dismiss.getString("action"))
    }
}
