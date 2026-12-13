package systems.ming.assistant

import android.content.Intent
import android.os.SystemClock
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.CheckBox
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/** Opt-in public delivery acceptance. Uses the APK's real channel, trust anchor and TLS defaults. */
@RunWith(AndroidJUnit4::class)
class MingLitePublishedChannelTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private fun onMain(action: () -> Unit) = instrumentation.runOnMainSync(action)
    private fun descendants(view: View): List<View> = listOf(view) + if (view is ViewGroup) {
        (0 until view.childCount).flatMap { descendants(view.getChildAt(it)) }
    } else emptyList()

    @Test
    fun publicSignedComponentsInstallOnlyAfterConsentAndSeparateDownloadConfirmation() = runBlocking {
        assumeTrue("Public channel acceptance is opt-in", InstrumentationRegistry.getArguments()
            .getString("mingLitePublicInstall") == "true")
        assertTrue("Build the APK with its published Lite channel", BuildConfig.MING_LITE_MANIFEST_URL.isNotBlank())
        val context = instrumentation.targetContext
        val consent = context.getSharedPreferences("ming-lite-consent", 0)
        val savedVersion = consent.getString("noticeVersion", null)
        val savedTime = consent.getLong("acceptedAt", 0)
        consent.edit().clear().commit()
        val remoteSettings = context.getSharedPreferences("ming", 0).all.toMap()
        val directory = File(context.noBackupFilesDir, "ming-os-lite")
        val installer = MingLiteInstaller(directory)
        val before = installer.activeRootfs()
        val activity = instrumentation.startActivitySync(Intent(context, MingLiteActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) as MingLiteActivity
        fun views() = descendants(activity.findViewById(android.R.id.content))
        fun button(text: String) = views().filterIsInstance<Button>().single { it.text.toString() == text }
        fun dialog() = MingLiteActivity::class.java.getDeclaredField("releaseDialog")
            .apply { isAccessible = true }.get(activity) as? AlertDialog
        fun waitFor(timeout: Long, condition: () -> Boolean) {
            val deadline = SystemClock.elapsedRealtime() + timeout
            while (SystemClock.elapsedRealtime() < deadline) {
                var complete = false
                onMain { complete = condition() }
                if (complete) return
                SystemClock.sleep(100)
            }
            var text = ""
            onMain { text = views().filterIsInstance<TextView>().joinToString("\n") { it.text.toString() } }
            fail("Public installer timed out\n$text")
        }
        fun screenshot(name: String) {
            val folder = File(context.getExternalFilesDir(null), "android-qa").apply { mkdirs() }
            instrumentation.uiAutomation.takeScreenshot().also { bitmap ->
                File(folder, name).outputStream().use { bitmap.compress(android.graphics.Bitmap.CompressFormat.PNG, 100, it) }
                bitmap.recycle()
            }
        }
        try {
            instrumentation.waitForIdleSync()
            onMain {
                assertFalse(button("同意并检查安装组件").isEnabled)
                views().filterIsInstance<ScrollView>().single().fullScroll(View.FOCUS_DOWN)
            }
            waitFor(5_000) { views().filterIsInstance<CheckBox>().single().isEnabled }
            onMain {
                views().filterIsInstance<CheckBox>().single().isChecked = true
                button("同意并检查安装组件").performClick()
            }
            waitFor(90_000) { dialog()?.isShowing == true }
            assertEquals("Checking must not install or activate a runtime", before, installer.activeRootfs())
            screenshot("ming-lite-public-confirm.png")
            onMain { dialog()!!.getButton(AlertDialog.BUTTON_POSITIVE).performClick() }
            waitFor(20 * 60_000) { button("同意并检查安装组件").isEnabled }
            onMain {
                assertTrue(views().filterIsInstance<TextView>().joinToString("\n") { it.text.toString() },
                    views().filterIsInstance<TextView>().any { it.text.contains("已安装组件") })
                assertTrue(button("验证并使用手机本机").isEnabled)
            }
            assertNotEquals("The public installer must activate a new version directory", before, installer.activeRootfs())
            assertTrue(MingLiteRuntime(context).available)
            assertEquals(remoteSettings, context.getSharedPreferences("ming", 0).all)
            screenshot("ming-lite-public-installed.png")
            onMain { button("验证并使用手机本机").performClick() }
            waitFor(45_000) { activity.isFinishing || activity.isDestroyed }
            assertEquals(remoteSettings, context.getSharedPreferences("ming", 0).all)
        } finally {
            onMain { activity.finish() }
            consent.edit().clear().apply {
                if (savedVersion != null) putString("noticeVersion", savedVersion).putLong("acceptedAt", savedTime)
            }.commit()
        }
    }
}
