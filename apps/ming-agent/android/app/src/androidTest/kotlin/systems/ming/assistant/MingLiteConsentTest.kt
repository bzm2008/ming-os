package systems.ming.assistant

import android.content.Intent
import android.os.SystemClock
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.CheckBox
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatDialog
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

@RunWith(AndroidJUnit4::class)
class MingLiteConsentTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val context = instrumentation.targetContext
    private val preferences get() = context.getSharedPreferences("ming-lite-consent", 0)

    private fun onMain(action: () -> Unit) = instrumentation.runOnMainSync(action)
    private fun waitFor(condition: () -> Boolean) {
        val deadline = SystemClock.elapsedRealtime() + 5_000
        while (SystemClock.elapsedRealtime() < deadline) {
            var complete = false
            onMain { complete = condition() }
            if (complete) return
            SystemClock.sleep(40)
        }
        fail("UI did not finish its transition")
    }
    private fun descendants(view: View): List<View> = listOf(view) + if (view is ViewGroup) {
        (0 until view.childCount).flatMap { descendants(view.getChildAt(it)) }
    } else emptyList()
    private fun views(activity: MingLiteActivity) = descendants(activity.findViewById(android.R.id.content))
    private fun button(activity: MingLiteActivity) = views(activity).filterIsInstance<Button>()
        .single { it.text.toString() == "同意并检查安装组件" }
    private fun start(): MingLiteActivity = (instrumentation.startActivitySync(
        Intent(context, MingLiteActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) as MingLiteActivity)
        .also { instrumentation.waitForIdleSync() }

    @Test
    fun enteringAndLeavingNeverAcceptsNoticeOrCreatesAnEnvironment() {
        preferences.edit().clear().commit()
        val remoteSettings = context.getSharedPreferences("ming", 0).all.toMap()
        val before = File(context.noBackupFilesDir, "ming-os-lite").list()?.toSet().orEmpty()
        val activity = start()
        try {
            onMain {
                assertFalse(button(activity).isEnabled)
                assertFalse(views(activity).filterIsInstance<CheckBox>().single().isChecked)
                assertTrue(views(activity).filterIsInstance<TextView>().any { it.text.contains("默认使用远程主机") })
            }
            assertNull(preferences.getString("noticeVersion", null))
            assertEquals(before, File(context.noBackupFilesDir, "ming-os-lite").list()?.toSet().orEmpty())
        } finally { onMain { activity.finish() }; instrumentation.waitForIdleSync() }
        assertNull(preferences.getString("noticeVersion", null))
        assertEquals("The default remote connection must be preserved", remoteSettings,
            context.getSharedPreferences("ming", 0).all)
    }

    @Test
    fun readingAndCheckingAreRequiredBeforeExplicitConsent() {
        preferences.edit().clear().commit()
        val activity = start()
        try {
            onMain { views(activity).filterIsInstance<ScrollView>().single().fullScroll(View.FOCUS_DOWN) }
            waitFor { views(activity).filterIsInstance<CheckBox>().single().isEnabled }
            onMain {
                val agreement = views(activity).filterIsInstance<CheckBox>().single()
                assertTrue(agreement.isEnabled)
                assertFalse(button(activity).isEnabled)
                agreement.isChecked = true
                assertTrue(button(activity).isEnabled)
            }
            assertNull("Checking the box alone must not save consent", preferences.getString("noticeVersion", null))
            // Default debug builds deliberately have no unreleased runtime URL or release key.
            if (BuildConfig.MING_LITE_MANIFEST_URL.isBlank()) {
                onMain { button(activity).performClick() }
                waitFor { button(activity).isEnabled }
                assertEquals(MING_LITE_NOTICE_VERSION, preferences.getString("noticeVersion", null))
                onMain {
                    assertTrue(views(activity).filterIsInstance<TextView>().any { it.text.contains("组件尚未发布") })
                }
            }
            val folder = File(context.getExternalFilesDir(null), "android-qa").apply { mkdirs() }
            instrumentation.uiAutomation.takeScreenshot().also { bitmap ->
                File(folder, "ming-lite-consent.png").outputStream().use {
                    bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it)
                }
                bitmap.recycle()
            }
        } finally {
            onMain { activity.finish() }
            instrumentation.waitForIdleSync()
            preferences.edit().clear().commit()
        }
    }

    @Test
    fun mainMenuOpensTheOptionalRuntimePageWithoutChangingRemoteSettings() {
        val before = context.getSharedPreferences("ming", 0).all.toMap()
        val activity = instrumentation.startActivitySync(Intent(context, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) as MainActivity
        try {
            instrumentation.waitForIdleSync()
            onMain {
                activity.findViewById<View>(R.id.navigationToggle).performClick()
                val menu = MainActivity::class.java.getDeclaredField("navigationDialog")
                    .apply { isAccessible = true }.get(activity) as AppCompatDialog
                val entry = menu.findViewById<Button>(R.id.localRuntime)!!
                entry.requestRectangleOnScreen(android.graphics.Rect(0, 0, entry.width, entry.height), true)
            }
            instrumentation.waitForIdleSync()
            onMain {
                val menu = MainActivity::class.java.getDeclaredField("navigationDialog")
                    .apply { isAccessible = true }.get(activity) as AppCompatDialog
                val entry = menu.findViewById<Button>(R.id.localRuntime)!!
                assertTrue(entry.getGlobalVisibleRect(android.graphics.Rect()))
                entry.performClick()
                assertFalse(menu.isShowing)
            }
            waitFor {
                instrumentation.uiAutomation.rootInActiveWindow
                    ?.findAccessibilityNodeInfosByText("返回远程对话")?.isNotEmpty() == true
            }
            assertEquals(before, context.getSharedPreferences("ming", 0).all)
            instrumentation.sendKeyDownUpSync(android.view.KeyEvent.KEYCODE_BACK)
        } finally {
            onMain { activity.finish() }
            instrumentation.waitForIdleSync()
        }
    }
}
