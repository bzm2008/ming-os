package systems.ming.assistant

import android.os.Build
import android.os.Bundle
import android.view.View
import android.widget.Button
import android.widget.CheckBox
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.enableEdgeToEdge
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.updatePadding
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import java.io.File

/** This page never changes the remote host, session, credentials or message routing. */
class MingLiteActivity : AppCompatActivity() {
    private lateinit var installer: MingLiteInstaller
    private lateinit var state: TextView
    private lateinit var agreement: CheckBox
    private lateinit var check: Button
    private lateinit var progress: ProgressBar
    private lateinit var cancel: Button
    private lateinit var startLocal: Button
    private var task: Job? = null
    private var readNotice = false
    private var releaseDialog: AlertDialog? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        installer = MingLiteInstaller(File(noBackupFilesDir, "ming-os-lite"))
        readNotice = getSharedPreferences("ming-lite-consent", MODE_PRIVATE)
            .getString("noticeVersion", null) == MING_LITE_NOTICE_VERSION
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(12), dp(20), dp(16))
            setBackgroundColor(0xfff5f6f8.toInt())
        }
        setContentView(content)
        ViewCompat.setOnApplyWindowInsetsListener(content) { view, insets ->
            val safe = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            view.updatePadding(dp(20) + safe.left, dp(12) + safe.top, dp(20) + safe.right, dp(16) + safe.bottom)
            insets
        }
        content.addView(Button(this).apply {
            text = "返回远程对话"
            setOnClickListener { finish() }
        })
        content.addView(label("Ming OS Lite", 24f))
        content.addView(label("可选的手机本机运行环境。铭荼默认使用远程主机。", 14f))
        state = label(statusText(), 14f)
        content.addView(state)

        val notice = label(NOTICE, 15f).apply { setPadding(dp(12), dp(12), dp(12), dp(12)) }
        val noticeScroll = ScrollView(this).apply {
            isFillViewport = true
            setBackgroundResource(R.drawable.panel_surface)
            contentDescription = "本机运行须知，请阅读到底部"
            addView(notice)
        }
        content.addView(noticeScroll, LinearLayout.LayoutParams(-1, 0, 1f).apply { topMargin = dp(8) })
        agreement = CheckBox(this).apply {
            text = "我已阅读并同意本机运行须知"
            isEnabled = readNotice
            isChecked = readNotice
            minHeight = dp(48)
            setOnCheckedChangeListener { _, _ -> updateActions() }
        }
        content.addView(agreement)
        check = Button(this).apply {
            text = "同意并检查安装组件"
            isEnabled = readNotice && agreement.isChecked
            setOnClickListener { checkComponents() }
        }
        content.addView(check)
        startLocal = Button(this).apply {
            text = "验证并使用手机本机"
            isEnabled = readNotice && agreement.isChecked
            visibility = if (MingLiteRuntime(this@MingLiteActivity).available) View.VISIBLE else View.GONE
            setOnClickListener {
                if (!readNotice || !agreement.isChecked || task?.isActive == true) return@setOnClickListener
                if (!saveConsent()) return@setOnClickListener
                task = lifecycleScope.launch {
                    setBusy(true)
                    try {
                        state.text = "正在验证 Linux 启动…"
                        MingLiteInstaller.requireConsent(getSharedPreferences("ming-lite-consent", MODE_PRIVATE)
                            .getString("noticeVersion", "").orEmpty())
                        MingLiteRuntime(this@MingLiteActivity).probe()
                        setResult(RESULT_OK)
                        finish()
                    } catch (error: Exception) {
                        state.text = error.message ?: "本机环境未能启动，请继续使用远程主机。"
                    } finally { setBusy(false) }
                }
            }
        }
        content.addView(startLocal)
        progress = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply {
            isIndeterminate = true
            visibility = View.GONE
        }
        content.addView(progress, LinearLayout.LayoutParams(-1, dp(6)))
        cancel = Button(this).apply {
            text = "取消"
            visibility = View.GONE
            setOnClickListener {
                isEnabled = false
                state.text = "正在取消…"
                task?.cancel()
            }
        }
        content.addView(cancel)
        fun markRead() {
            if (noticeScroll.height > 0 && notice.bottom <= noticeScroll.scrollY + noticeScroll.height) {
                readNotice = true
                agreement.isEnabled = true
                updateActions()
            }
        }
        noticeScroll.setOnScrollChangeListener { _, _, _, _, _ -> markRead() }
        noticeScroll.post { markRead() }
    }

    private fun checkComponents() {
        if (!readNotice || !agreement.isChecked || task?.isActive == true) return
        if (!saveConsent()) return
        task = lifecycleScope.launch {
            setBusy(true)
            try {
                val release = installer.check(MING_LITE_NOTICE_VERSION, Build.SUPPORTED_ABIS.toList())
                state.text = "组件签名已验证，请确认下载。"
                releaseDialog = AlertDialog.Builder(this@MingLiteActivity)
                    .setTitle("安装 Ming OS Lite ${release.version}")
                    .setMessage("基础系统 Debian 13 · ARM64\n下载 ${mb(release.size)} MB\n安装需要至少 ${mb(MingLiteInstaller.requiredSpace(release))} MB 可用空间\n\n安装后可点击「验证并使用手机本机」启动本机环境。模型请求使用已登录的 SCA 账户。")
                    .setNegativeButton("暂不安装", null)
                    .setPositiveButton("下载并安装") { _, _ -> install(release) }
                    .show()
            } catch (error: CancellationException) {
                state.text = "已取消，继续使用远程主机。"
                throw error
            } catch (error: Exception) {
                state.text = error.message ?: "无法检查本机组件，请稍后重试。"
            } finally { setBusy(false) }
        }
    }

    private fun saveConsent(): Boolean {
        // Only an explicit install/check/start action records consent.
        val saved = getSharedPreferences("ming-lite-consent", MODE_PRIVATE).edit()
            .putString("noticeVersion", MING_LITE_NOTICE_VERSION).putLong("acceptedAt", System.currentTimeMillis()).commit()
        if (!saved) state.text = "无法保存须知确认，请检查手机存储空间后重试。"
        return saved
    }

    private fun install(release: MingLiteRelease) {
        if (task?.isActive == true) return
        task = lifecycleScope.launch {
            setBusy(true)
            try {
                installer.install(release, MING_LITE_NOTICE_VERSION) { text ->
                    runOnUiThread { if (!isDestroyed) state.text = text }
                }
                state.text = statusText()
                startLocal.visibility = if (MingLiteRuntime(this@MingLiteActivity).available) View.VISIBLE else View.GONE
            } catch (error: CancellationException) {
                state.text = "安装已取消，继续使用远程主机。"
                throw error
            } catch (error: Exception) {
                state.text = error.message ?: "组件安装失败，可重新尝试。"
            } finally { setBusy(false) }
        }
    }

    private fun setBusy(busy: Boolean) {
        progress.visibility = if (busy) View.VISIBLE else View.GONE
        cancel.visibility = if (busy) View.VISIBLE else View.GONE
        cancel.isEnabled = busy
        agreement.isEnabled = readNotice && !busy
        check.isEnabled = !busy && readNotice && agreement.isChecked
        startLocal.isEnabled = !busy && readNotice && agreement.isChecked
    }

    private fun updateActions() {
        if (::check.isInitialized) check.isEnabled = readNotice && agreement.isChecked && task?.isActive != true
        if (::startLocal.isInitialized) startLocal.isEnabled = readNotice && agreement.isChecked && task?.isActive != true
    }

    private fun statusText(): String {
        val version = installer.installedVersion()
        return when {
            version != null && MingLiteRuntime(this).available -> "已安装组件 $version。可验证后切换手机本机，当前继续使用远程主机。"
            version != null -> "已安装组件 $version，应用缺少匹配的原生启动器，请更新应用。"
            !installer.configured -> "组件尚未发布。本机执行暂未开放，当前继续使用远程主机。"
            else -> "尚未安装。阅读须知并同意后，才能检查和下载组件。"
        }
    }

    private fun label(value: String, size: Float) = TextView(this).apply {
        text = value
        textSize = size
        setTextColor(0xff21252b.toInt())
        setPadding(0, dp(6), 0, dp(6))
    }

    private fun dp(value: Int) = (value * resources.displayMetrics.density).toInt()
    private fun mb(bytes: Long) = (bytes + 1024 * 1024 - 1) / (1024 * 1024)

    override fun onDestroy() {
        task?.cancel()
        releaseDialog?.dismiss()
        super.onDestroy()
    }

    companion object {
        internal val NOTICE = """
            本机运行须知

            本机运行是可选功能。默认远程对话可以继续使用，无需安装这些组件。

            安装内容
            Ming OS Lite 提供基于 Debian 13 的 ARM64 Linux 用户空间，共享手机的 Android 内核。组件用于在手机上运行铭荼引擎和文件处理工具。模型服务仍通过网络访问 SCA，并按账户规则消耗额度。

            下载与存储
            同意后先检查组件清单，再显示实际下载大小与安装所需空间。你确认下载后才开始传输，移动网络可能产生流量费用。下载、解压或校验中断后可以重试，未完成的组件不会启用。

            手机资源与后台运行
            本机任务会使用手机的处理器、内存和电量，可能引起发热。Android 可能限制或结束后台任务，锁屏后持续运行需要结合设备实测。长时间任务可以继续交给远程主机。

            文件与账户
            环境与工作文件保存在应用私有存储。卸载应用或清除应用数据会删除这些内容，请通过系统文件入口另存重要成果。模型请求会携带任务所需的文字或附件。请核对工具执行和文件修改的结果。

            安装确认
            安装器只接受发布公钥验证通过的组件清单，并校验文件大小与 SHA-256。取消或安装失败时，当前远程会话可继续使用。环境安装不会自动切换执行主机。

            请阅读以上须知。勾选同意后，可检查可用组件，并另行确认下载。
        """.trimIndent()
    }
}
