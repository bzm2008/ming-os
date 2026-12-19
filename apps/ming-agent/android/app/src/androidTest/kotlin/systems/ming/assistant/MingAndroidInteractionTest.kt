package systems.ming.assistant

import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Matrix
import android.view.MotionEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.os.SystemClock
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatDialog
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import okio.Buffer
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.ByteArrayOutputStream
import java.io.File

/** Exercises the real Activity against an isolated relay, with no production credentials. */
@RunWith(AndroidJUnit4::class)
class MingAndroidInteractionTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private fun onMain(action: () -> Unit) = instrumentation.runOnMainSync(action)

    private fun waitFor(label: String, condition: () -> Boolean) {
        val deadline = SystemClock.elapsedRealtime() + 8_000
        while (SystemClock.elapsedRealtime() < deadline) {
            var ready = false
            onMain { ready = condition() }
            if (ready) return
            SystemClock.sleep(50)
        }
        fail("Timed out waiting for $label")
    }

    private fun views(view: View): List<View> = listOf(view) + if (view is ViewGroup) {
        (0 until view.childCount).flatMap { views(view.getChildAt(it)) }
    } else emptyList()

    private fun waitForWindowText(text: String) {
        waitFor("window containing $text") {
            instrumentation.uiAutomation.rootInActiveWindow
                ?.findAccessibilityNodeInfosByText(text)?.isNotEmpty() == true
        }
    }

    private fun clickWindowText(text: String, index: Int = 0) {
        val automation = instrumentation.uiAutomation
        waitFor("clickable $text") {
            val target = automation.rootInActiveWindow?.findAccessibilityNodeInfosByText(text)
                ?.filter { it.text?.toString() == text && it.isClickable }?.getOrNull(index)
            target?.performAction(AccessibilityNodeInfo.ACTION_CLICK) == true
        }
        instrumentation.waitForIdleSync()
    }

    private fun field(activity: MainActivity, name: String): Any? =
        MainActivity::class.java.getDeclaredField(name).apply { isAccessible = true }.get(activity)

    private fun doubleTap(view: View) {
        // Dialog entrance animations must finish before screen-coordinate input.
        instrumentation.waitForIdleSync()
        SystemClock.sleep(400)
        val origin = IntArray(2)
        var x = 0f
        var y = 0f
        onMain {
            view.getLocationOnScreen(origin)
            x = origin[0] + view.width / 2f
            y = origin[1] + view.height / 2f
        }
        repeat(2) {
            val now = SystemClock.uptimeMillis()
            val down = MotionEvent.obtain(now, now, MotionEvent.ACTION_DOWN, x, y, 0)
            val up = MotionEvent.obtain(now, now + 40, MotionEvent.ACTION_UP, x, y, 0)
            instrumentation.sendPointerSync(down)
            SystemClock.sleep(40)
            instrumentation.sendPointerSync(up)
            down.recycle()
            up.recycle()
            SystemClock.sleep(70)
        }
        instrumentation.waitForIdleSync()
    }

    private fun capture(name: String) {
        instrumentation.waitForIdleSync()
        SystemClock.sleep(400)
        val directory = File(instrumentation.targetContext.filesDir, "android-qa").apply { mkdirs() }
        val bitmap = instrumentation.uiAutomation.takeScreenshot()
        File(directory, "$name.png").outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
        bitmap.recycle()
    }

    @Test
    fun connectionQueueGalleryAndAccountControlsRemainUsable() {
        val bitmap = Bitmap.createBitmap(640, 480, Bitmap.Config.ARGB_8888).apply { eraseColor(Color.rgb(205, 225, 216)) }
        val image = ByteArrayOutputStream().also { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }.toByteArray()
        bitmap.recycle()
        val files = listOf("dd153035-c236-46b5-97dd-af1e68b942b1", "dd153035-c236-46b5-97dd-af1e68b942b2").mapIndexed { index, id ->
            JSONObject().put("id", id).put("name", "参考图${index + 1}.png").put("mimeType", "image/png")
                .put("size", image.size).put("hostId", "desktop-a")
        }
        val hosts = JSONObject().put("defaultHostId", "desktop-a").put("hosts", JSONArray().put(
            JSONObject().put("id", "desktop-a").put("kind", "desktop").put("online", true)))
        val history = JSONArray()
        for (index in 1..130) {
            history.put(JSONObject().put("type", "msg").put("seq", index).put("session_id", "main")
                .put("msg_id", "earlier-$index").put("sender", JSONObject().put("kind", "user"))
                .put("body", JSONObject().put("text", "历史消息 $index")))
        }
        history.put(JSONObject().put("type", "msg").put("seq", 131).put("session_id", "main")
            .put("msg_id", "example-user").put("sender", JSONObject().put("kind", "user"))
            .put("body", JSONObject().put("text", "请参考这两张图片").put("attachments", JSONArray(files))))
            .put(JSONObject().put("type", "runtime").put("seq", 132).put("session_id", "main")
                .put("event", JSONObject().put("kind", "text").put("runId", "example-run").put("text", "我正在整理图片中的内容，你可以继续补充要求。")))
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse = when {
                request.requestUrl?.encodedPath == "/ws" -> MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
                    override fun onMessage(webSocket: WebSocket, text: String) {
                        if (JSONObject(text).optString("type") == "hello") {
                            webSocket.send(JSONObject(hosts.toString()).put("type", "welcome").put("relay_online", true).toString())
                        }
                    }
                })
                request.requestUrl?.encodedPath == "/api/workspace" -> MockResponse().setBody("""{
                    "relayOnline": true,
                    "feed":{"editions":[{"id":"edition","title":"周末小报 · 测试样例","units":[
                        {"id":"riverside","title":"一条适合周末慢走的河岸路线","summary":"从老街走到河堤，留出半天时间。","content":"第一段路线\n\n第二段路线","readAt":1},
                        {"id":"budget","title":"家庭记账，先从固定支出开始","summary":"看看每月有哪些重复的付款。","saved":true}]}]},
                    "goals":[{"id":"g","title":"本月家庭收支复盘","status":"active"}]
                }""")
                request.requestUrl?.encodedPath == "/api/hosts" -> MockResponse().setBody(hosts.toString())
                request.requestUrl?.encodedPath == "/api/history" -> MockResponse().setBody(
                    JSONObject().put("messages", history).put("has_more", false).toString())
                request.requestUrl?.encodedPath?.startsWith("/api/files/") == true ->
                    MockResponse().setHeader("Content-Type", "image/png").setBody(Buffer().write(image))
                else -> MockResponse().setResponseCode(404)
            }
        }
        server.start()
        val access = ImAccess(server.url("/"), "isolated-ui-test")
        val activity = instrumentation.startActivitySync(Intent(instrumentation.targetContext, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) as MainActivity
        try {
            waitFor("initial account load") { (field(activity, "accountJob") as? kotlinx.coroutines.Job)?.isActive != true }
            onMain {
                MainActivity::class.java.getDeclaredField("legacy").apply { isAccessible = true }.set(activity, access)
                MainActivity::class.java.getDeclaredField("workspace").apply { isAccessible = true }
                    .set(activity, ScaWorkspace(access, "isolated-${server.port}", "模拟验收"))
                MainActivity::class.java.getDeclaredMethod("openSession", MingSession::class.java).apply { isAccessible = true }
                    .invoke(activity, MingSession("main", "与铭荼的对话"))
            }
            onMain {
                MainActivity::class.java.getDeclaredMethod("renderUsage", ScaUsage::class.java).apply { isAccessible = true }
                    .invoke(activity, ScaUsage("测试套餐", 12.0, 70.0, 58.0, "CNY", 20, true))
            }
            waitFor("history and running state") {
                activity.findViewById<TextView>(R.id.status).text == MingImClient.ONLINE &&
                    activity.findViewById<Button>(R.id.send).text == "排队"
            }
            instrumentation.waitForIdleSync()
            onMain { activity.findViewById<android.widget.ScrollView>(R.id.transcriptScroll).fullScroll(View.FOCUS_DOWN) }
            onMain {
                val root = activity.findViewById<View>(R.id.mingLayout)
                val transcript = activity.findViewById<View>(R.id.transcriptScroll)
                assertTrue("Chat must occupy most of the page", transcript.height > root.height * .6f)
                assertEquals(View.VISIBLE, activity.findViewById<View>(R.id.stop).visibility)
            }
            capture("chat")
            onMain {
                val transcript = activity.findViewById<ViewGroup>(R.id.transcript)
                assertEquals(120, transcript.childCount)
                activity.findViewById<android.widget.ScrollView>(R.id.transcriptScroll).scrollTo(0, 0)
            }
            instrumentation.waitForIdleSync()
            val anchor = activity.findViewById<ViewGroup>(R.id.transcript).getChildAt(0)
            val before = IntArray(2)
            onMain {
                anchor.getLocationOnScreen(before)
                activity.findViewById<Button>(R.id.earlierMessages).performClick()
            }
            instrumentation.waitForIdleSync()
            onMain {
                val transcript = activity.findViewById<ViewGroup>(R.id.transcript)
                assertEquals(132, transcript.childCount)
                assertEquals(View.GONE, activity.findViewById<Button>(R.id.earlierMessages).visibility)
                val after = IntArray(2).also(anchor::getLocationOnScreen)
                assertEquals(before[1], after[1])
                activity.findViewById<android.widget.ScrollView>(R.id.transcriptScroll).fullScroll(View.FOCUS_DOWN)
                activity.findViewById<View>(R.id.navigationToggle).performClick()
                val menu = field(activity, "navigationDialog") as AppCompatDialog
                menu.findViewById<Button>(R.id.workspaceOpen)!!.performClick()
            }
            waitForWindowText("周末小报")
            capture("workspace")
            val window = instrumentation.uiAutomation.rootInActiveWindow
            val read = window.findAccessibilityNodeInfosByText("再读").first()
            assertTrue(read.performAction(android.view.accessibility.AccessibilityNodeInfo.ACTION_CLICK))
            waitForWindowText("第二段路线")
            clickWindowText("关闭")
            waitForWindowText("个人工作区")
            clickWindowText("关闭")
            waitFor("workspace closed") { activity.window.decorView.hasWindowFocus() }
            onMain {
                activity.findViewById<EditText>(R.id.message).setText("整理完成后，再生成一份 PDF")
                activity.findViewById<Button>(R.id.send).performClick()
            }
            waitFor("queued draft") { activity.findViewById<TextView>(R.id.outboxStatus).text.contains("1 条排队") }
            onMain { activity.findViewById<android.widget.ScrollView>(R.id.transcriptScroll).fullScroll(View.FOCUS_DOWN) }
            SystemClock.sleep(300)
            capture("queued")
            onMain { activity.findViewById<View>(R.id.status).performClick() }
            instrumentation.waitForIdleSync()
            capture("connection")
            instrumentation.sendKeyDownUpSync(android.view.KeyEvent.KEYCODE_BACK)
            waitFor("connection details closed") { activity.window.decorView.hasWindowFocus() }
            onMain { activity.findViewById<View>(R.id.navigationToggle).performClick() }
            waitFor("navigation menu") { (field(activity, "navigationDialog") as AppCompatDialog).isShowing }
            onMain {
                val menu = field(activity, "navigationDialog") as AppCompatDialog
                assertTrue(menu.findViewById<View>(R.id.accountPanel)!!.isShown)
                assertTrue(menu.findViewById<View>(R.id.selectModel)!!.isEnabled)
                assertTrue(menu.findViewById<View>(R.id.sessions)!!.isEnabled)
                assertTrue(menu.findViewById<View>(R.id.newSession)!!.isEnabled)
                assertTrue(menu.findViewById<View>(R.id.workspaceOpen)!!.isEnabled)
                assertTrue(menu.findViewById<View>(R.id.settingsToggle)!!.isShown)
                assertNull("Account controls must leave the chat viewport", activity.findViewById<View>(R.id.accountPanel))
            }
            capture("menu")
            onMain {
                val menu = field(activity, "navigationDialog") as AppCompatDialog
                menu.findViewById<Button>(R.id.selectModel)!!.performClick()
                assertFalse(menu.isShowing)
            }
            instrumentation.waitForIdleSync()
            waitForWindowText("模型与思考")
            for (label in listOf("主模型", "子代理", "孙代理")) waitForWindowText(label)
            capture("model-policy")
            fun reopenPolicy() {
                waitFor("return to chat") { activity.window.decorView.hasWindowFocus() }
                onMain {
                    activity.findViewById<View>(R.id.navigationToggle).performClick()
                    val menu = field(activity, "navigationDialog") as AppCompatDialog
                    menu.findViewById<Button>(R.id.selectModel)!!.performClick()
                }
                waitForWindowText("孙代理")
            }
            clickWindowText("思考 · Auto", 1)
            waitForWindowText("子代理 · 思考强度")
            clickWindowText("高")
            waitForWindowText("思考 · 高")
            clickWindowText("保存")
            reopenPolicy()
            waitForWindowText("思考 · 高")
            clickWindowText("思考 · 高")
            clickWindowText("低")
            waitForWindowText("思考 · 低")
            clickWindowText("取消")
            reopenPolicy()
            waitForWindowText("思考 · 高")
            clickWindowText("恢复 Auto")
            reopenPolicy()
            waitFor("three automatic efforts") {
                instrumentation.uiAutomation.rootInActiveWindow?.findAccessibilityNodeInfosByText("思考 · Auto")?.size == 3
            }
            clickWindowText("取消")
            waitFor("policy closed") { activity.window.decorView.hasWindowFocus() }
            onMain {
                activity.findViewById<View>(R.id.navigationToggle).performClick()
                val menu = field(activity, "navigationDialog") as AppCompatDialog
                val settings = menu.findViewById<Button>(R.id.settingsToggle)!!
                settings.requestRectangleOnScreen(android.graphics.Rect(0, 0, settings.width, settings.height), true)
            }
            instrumentation.waitForIdleSync()
            onMain {
                val menu = field(activity, "navigationDialog") as AppCompatDialog
                val settings = menu.findViewById<Button>(R.id.settingsToggle)!!
                assertTrue(settings.getGlobalVisibleRect(android.graphics.Rect()))
                settings.performClick()
            }
            instrumentation.waitForIdleSync()
            waitForWindowText("账户与设置")
            instrumentation.sendKeyDownUpSync(android.view.KeyEvent.KEYCODE_BACK)
            onMain {
                val card = views(activity.findViewById(R.id.transcript)).first {
                    it.contentDescription?.toString() == "打开附件 参考图1.png"
                }
                assertFalse("Attachment cards must not contain action rows", views(card).filterIsInstance<Button>().any { it.text == "下载" || it.text == "预览" })
                views(card).filterIsInstance<Button>().single().performClick()
            }
            instrumentation.waitForIdleSync()
            waitForWindowText("下载")
            waitForWindowText("在资源库查看")
            instrumentation.sendKeyDownUpSync(android.view.KeyEvent.KEYCODE_BACK)
            onMain {
                views(activity.findViewById(R.id.transcript)).first {
                    it.contentDescription?.toString() == "打开附件 参考图1.png"
                }.performClick()
            }
            waitFor("image gallery") { (field(activity, "filePreviewDialog") as? AlertDialog)?.isShowing == true }
            capture("gallery")
            onMain {
                val dialog = field(activity, "filePreviewDialog") as AlertDialog
                assertFalse(dialog.getButton(AlertDialog.BUTTON_NEGATIVE).isEnabled)
                assertTrue(dialog.getButton(AlertDialog.BUTTON_NEUTRAL).isEnabled)
                dialog.getButton(AlertDialog.BUTTON_NEUTRAL).performClick()
            }
            waitFor("next gallery image") {
                val dialog = field(activity, "filePreviewDialog") as? AlertDialog
                dialog?.isShowing == true && dialog.getButton(AlertDialog.BUTTON_NEGATIVE).isEnabled
            }
            onMain {
                val dialog = field(activity, "filePreviewDialog") as AlertDialog
                assertFalse(dialog.getButton(AlertDialog.BUTTON_NEUTRAL).isEnabled)
                val imageView = views(dialog.window!!.decorView).filterIsInstance<MingImageView>().single()
                assertTrue(imageView.width > 0 && imageView.height > 0)
            }
            lateinit var previewImage: MingImageView
            var initialScale = 0f
            onMain {
                val dialog = field(activity, "filePreviewDialog") as AlertDialog
                previewImage = views(dialog.window!!.decorView).filterIsInstance<MingImageView>().single()
                val values = FloatArray(9)
                previewImage.imageMatrix.getValues(values)
                initialScale = values[Matrix.MSCALE_X]
            }
            doubleTap(previewImage)
            onMain {
                val values = FloatArray(9)
                previewImage.imageMatrix.getValues(values)
                assertEquals(initialScale * 2.5f, values[Matrix.MSCALE_X], 0.01f)
            }
            capture("gallery-zoom")
            doubleTap(previewImage)
            onMain {
                val values = FloatArray(9)
                previewImage.imageMatrix.getValues(values)
                assertEquals(initialScale, values[Matrix.MSCALE_X], 0.01f)
                (field(activity, "filePreviewDialog") as AlertDialog).dismiss()
            }
            waitFor("conversation window focus") { activity.window.decorView.hasWindowFocus() }
            onMain {
                activity.findViewById<EditText>(R.id.message).requestFocus()
                val keyboard = activity.getSystemService(android.content.Context.INPUT_METHOD_SERVICE) as android.view.inputmethod.InputMethodManager
                keyboard.showSoftInput(activity.findViewById(R.id.message), android.view.inputmethod.InputMethodManager.SHOW_IMPLICIT)
            }
            waitFor("software keyboard") {
                ViewCompat.getRootWindowInsets(activity.findViewById(R.id.mingLayout))
                    ?.isVisible(WindowInsetsCompat.Type.ime()) == true
            }
            SystemClock.sleep(600)
            onMain {
                val composer = activity.findViewById<View>(R.id.composerContainer)
                assertTrue(composer.isShown)
                assertTrue(composer.height > 0)
                assertNull(activity.findViewById<View>(R.id.accountPanel))
                val transcript = activity.findViewById<View>(R.id.transcriptScroll)
                assertTrue("Typing must leave room to read", transcript.height > 80 * activity.resources.displayMetrics.density)
                val origin = IntArray(2).also(composer::getLocationOnScreen)
                val insets = ViewCompat.getRootWindowInsets(composer)!!
                assertTrue("Composer is covered by keyboard", origin[1] + composer.height <=
                    activity.window.decorView.height - insets.getInsets(WindowInsetsCompat.Type.ime()).bottom)
            }
            onMain {
                val scroll = activity.findViewById<android.widget.ScrollView>(R.id.transcriptScroll)
                val content = scroll.getChildAt(0)
                assertTrue("Keyboard must preserve the latest visible message", content.bottom - scroll.scrollY - scroll.height < 20)
            }
            capture("keyboard")
            instrumentation.sendKeyDownUpSync(android.view.KeyEvent.KEYCODE_BACK)
            waitFor("header restored") { activity.findViewById<View>(R.id.petDock).visibility == View.VISIBLE }
            onMain {
                (field(activity, "client") as MingImClient).clearPending()
                activity.finish()
            }
        } finally {
            onMain { if (!activity.isFinishing) activity.finish() }
            instrumentation.waitForIdleSync()
            server.shutdown()
        }
    }
}
