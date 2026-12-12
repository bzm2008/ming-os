package systems.ming.assistant

import android.animation.ValueAnimator
import android.content.ActivityNotFoundException
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Typeface
import android.graphics.ImageDecoder
import android.graphics.drawable.GradientDrawable
import android.graphics.pdf.PdfRenderer
import android.net.Uri
import android.os.Bundle
import android.os.ParcelFileDescriptor
import android.os.SystemClock
import android.text.SpannableString
import android.text.Spanned
import android.text.style.RelativeSizeSpan
import android.text.util.Linkify
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.ArrayAdapter
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import android.widget.VideoView
import android.widget.MediaController
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.updatePadding
import androidx.core.content.FileProvider
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.IOException
import java.io.File
import java.text.NumberFormat
import java.util.Locale
import java.util.UUID

class MainActivity : AppCompatActivity() {
    companion object {
        private const val MAIN_SESSION_ID = "main"
        private const val MAIN_SESSION_TITLE = "与铭荼的对话"
    }

    private data class BubbleRow(
        val container: LinearLayout,
        val senderView: TextView,
        val bodyView: TextView,
        val sender: String,
        val files: List<MingFile>
    )

    private lateinit var titleView: TextView
    private lateinit var status: TextView
    private lateinit var hostStatus: TextView
    private lateinit var runStatus: TextView
    private lateinit var petDock: View
    private lateinit var petDockImage: ImageView
    private lateinit var petDockStatus: TextView
    private lateinit var workspaceOpen: Button
    private lateinit var sendError: TextView
    private lateinit var transcript: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var message: EditText
    private lateinit var stop: Button
    private lateinit var sessions: Button
    private lateinit var send: Button
    private lateinit var attach: Button
    private lateinit var attachmentDraft: TextView
    private lateinit var login: Button
    private lateinit var reconnect: Button
    private lateinit var logout: Button
    private lateinit var newSession: Button
    private lateinit var fontToggle: Button
    private lateinit var settingsToggle: Button
    private lateinit var mainSessionBtn: Button
    private lateinit var accountPanel: LinearLayout
    private lateinit var accountSummary: TextView
    private lateinit var usageProgress: ProgressBar
    private lateinit var usageCaption: TextView
    private lateinit var refreshUsage: Button
    private lateinit var selectModel: Button
    private lateinit var tokenStore: ScaTokenStore
    private val prefs by lazy { getSharedPreferences("ming", MODE_PRIVATE) }
    private val sca = MingScaClient()
    private val updates = MingUpdateChecker()
    private var hostState = MingHostState()
    private var hostsJob: Job? = null
    private var updateJob: Job? = null
    private var workspaceJob: Job? = null
    private val ticketLock = Mutex()
    private var bearer: String? = null
    private var workspace: ScaWorkspace? = null
    private var legacy: ImAccess? = null
    private var accountChange = 0
    private var accountJob: Job? = null
    private var sessionsJob: Job? = null
    private var usageJob: Job? = null
    private var currentUsage: ScaUsage? = null
    private var modelCatalog: List<ScaModel> = listOf(ScaModel("auto", "Auto", true))
    private var currentModelId = "auto"
    private var currentPetPhase = PetPhase.IDLE
    private var currentPetStatus = "可以开始"
    private var client: MingImClient? = null
    private var largeFont = false
    private val rows = mutableMapOf<String, BubbleRow>()
    private val files by lazy { MingFiles(contentResolver) }
    private val thumbnailSlots = Semaphore(2)
    private val selectedFiles = mutableListOf<PickedMingFile>()
    private var fileJob: Job? = null
    private var pickerClient: MingImClient? = null
    private data class FileSelection(val session: String, val account: Int, val file: MingFile)
    private var savingFile: FileSelection? = null
    private lateinit var nestedCorners: NestedCorners
    private var filePreviewDialog: AlertDialog? = null
    private val selectFiles = registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        val target = pickerClient
        pickerClient = null
        if (target == null || client !== target || uris.isEmpty()) return@registerForActivityResult
        if (uris.size + selectedFiles.size > 5) {
            showErrorBanner("每条消息最多添加 5 个附件")
            return@registerForActivityResult
        }
        try {
            selectedFiles.addAll(uris.map(files::picked))
            renderAttachmentDraft()
        } catch (error: Exception) {
            showErrorBanner(error.message ?: "无法添加附件")
        }
    }
    private val saveFile = registerForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { uri ->
        val selection = savingFile
        savingFile = null
        if (selection != null && uri != null && selection.account == accountChange) useFile(selection, uri)
    }

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        enableEdgeToEdge()
        setContentView(R.layout.activity_main)
        val layout = findViewById<View>(R.id.mingLayout)
        nestedCorners = NestedCorners(layout)
        nestedCorners.add(findViewById(R.id.composerContainer), dp(18f).toFloat())
        val padding = layout.paddingLeft
        ViewCompat.setOnApplyWindowInsetsListener(layout) { view, insets ->
            val safe = insets.getInsets(WindowInsetsCompat.Type.systemBars() or
                WindowInsetsCompat.Type.displayCutout() or WindowInsetsCompat.Type.ime())
            view.updatePadding(padding + safe.left, padding + safe.top, padding + safe.right, padding + safe.bottom)
            insets
        }
        titleView = findViewById(R.id.title)
        status = findViewById(R.id.status)
        hostStatus = findViewById(R.id.hostStatus)
        hostStatus.setOnClickListener { chooseHost() }
        runStatus = findViewById(R.id.runStatus)
        petDock = findViewById(R.id.petDock)
        petDockImage = findViewById(R.id.petDockImage)
        petDockStatus = findViewById(R.id.petDockStatus)
        petDock.setOnClickListener { showPetStatusDialog() }
        workspaceOpen = findViewById(R.id.workspaceOpen)
        workspaceOpen.setOnClickListener { showWorkspaceDialog() }
        sendError = findViewById(R.id.sendError)
        transcript = findViewById(R.id.transcript)
        scroll = findViewById(R.id.transcriptScroll)
        message = findViewById(R.id.message)
        stop = findViewById(R.id.stop)
        sessions = findViewById(R.id.sessions)
        send = findViewById(R.id.send)
        login = findViewById(R.id.login)
        reconnect = findViewById(R.id.reconnect)
        logout = findViewById(R.id.logout)
        newSession = findViewById(R.id.newSession)
        fontToggle = findViewById(R.id.fontToggle)
        settingsToggle = findViewById(R.id.settingsToggle)
        mainSessionBtn = findViewById(R.id.mainSessionBtn)
        accountPanel = findViewById(R.id.accountPanel)
        accountSummary = findViewById(R.id.accountSummary)
        usageProgress = findViewById(R.id.usageProgress)
        usageCaption = findViewById(R.id.usageCaption)
        refreshUsage = findViewById(R.id.refreshUsage)
        selectModel = findViewById(R.id.selectModel)
        attach = findViewById(R.id.attachFile)
        attachmentDraft = findViewById(R.id.attachmentDraft)
        tokenStore = ScaTokenStore(this)

        largeFont = prefs.getBoolean("large_font", false)
        applyFontSize()
        updatePetStatus("可以开始")
        workspaceOpen.visibility = View.VISIBLE

        accountPanel.background = roundedBox(0xffffffff.toInt(), 0xffe2e5ea.toInt(), 10f)
        nestedCorners.add(accountPanel, dp(10f).toFloat())
        runStatus.background = roundedBox(0xffeef3f0.toInt(), 0xffcdded5.toInt(), 8f)
        sendError.background = roundedBox(0xfffdf2f1.toInt(), 0xffefd0cd.toInt(), 8f)

        login.setOnClickListener { if (bearer == null) startDeviceLogin() else retryWorkspace() }
        reconnect.setOnClickListener {
            sendError.visibility = View.GONE
            if (client != null) client?.connect() else retryWorkspace()
        }
        logout.setOnClickListener { clearAccount("已退出 SCA 账户") }
        fontToggle.setOnClickListener {
            largeFont = !largeFont
            prefs.edit().putBoolean("large_font", largeFont).apply()
            applyFontSize()
        }
        settingsToggle.setOnClickListener { showSettingsDialog() }
        mainSessionBtn.setOnClickListener {
            if (client?.sessionId != MAIN_SESSION_ID) {
                openSession(MingSession(MAIN_SESSION_ID, MAIN_SESSION_TITLE))
            }
        }
        attach.setOnClickListener {
            pickerClient = client
            selectFiles.launch(arrayOf("*/*"))
        }
        attachmentDraft.setOnClickListener {
            AlertDialog.Builder(this).setTitle("移除附件").setItems(selectedFiles.map { it.name }.toTypedArray()) { _, index ->
                if (index in selectedFiles.indices) selectedFiles.removeAt(index)
                renderAttachmentDraft()
            }.show()
        }
        send.setOnClickListener { sendWithAttachments() }
        stop.setOnClickListener { client?.stop() }
        sessions.setOnClickListener { selectSession() }
        newSession.setOnClickListener { createSession() }
        refreshUsage.setOnClickListener { refreshAccountUsage() }
        selectModel.setOnClickListener { chooseModel() }
        updateControls()
        runAccountJob {
            val savedToken = try {
                withContext(Dispatchers.IO) { tokenStore.read() }
            } catch (_: Exception) {
                withContext(Dispatchers.IO + NonCancellable) { tokenStore.clear() }
                null
            }
            bearer = savedToken?.takeIf(MingScaClient::isBearer)
            if (bearer != null) loadWorkspace()
            else {
                legacy = MingScaClient.legacyAccess(prefs.getString("hub_url", "").orEmpty(), prefs.getString("access_token", "").orEmpty())
                if (legacy != null) {
                    val id = prefs.getString("session_id", MAIN_SESSION_ID)?.takeIf(imId::matches) ?: MAIN_SESSION_ID
                    openSession(MingSession(id, if (id == MAIN_SESSION_ID) MAIN_SESSION_TITLE else "切换会话"))
                } else status.text = "登录 SCA 后自动连接桌面主机与主对话 main"
            }
        }
    }

    private fun dp(value: Float): Int =
        TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value, resources.displayMetrics).toInt()

    private fun roundedBox(fillColor: Int, strokeColor: Int, radiusDp: Float): GradientDrawable =
        GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = dp(radiusDp).toFloat()
            setColor(fillColor)
            setStroke(dp(1f).coerceAtLeast(1), strokeColor)
        }

    private fun applyFontSize() {
        val titleSize = if (largeFont) 21f else 19f
        val statusSize = if (largeFont) 15f else 13f
        val captionSize = if (largeFont) 14f else 12f
        val bodySize = if (largeFont) 18f else 16f
        titleView.setTextSize(TypedValue.COMPLEX_UNIT_SP, titleSize)
        status.setTextSize(TypedValue.COMPLEX_UNIT_SP, statusSize)
        hostStatus.setTextSize(TypedValue.COMPLEX_UNIT_SP, captionSize)
        accountSummary.setTextSize(TypedValue.COMPLEX_UNIT_SP, statusSize)
        usageCaption.setTextSize(TypedValue.COMPLEX_UNIT_SP, captionSize)
        runStatus.setTextSize(TypedValue.COMPLEX_UNIT_SP, statusSize)
        petDockStatus.setTextSize(TypedValue.COMPLEX_UNIT_SP, statusSize)
        sendError.setTextSize(TypedValue.COMPLEX_UNIT_SP, statusSize)
        message.setTextSize(TypedValue.COMPLEX_UNIT_SP, bodySize)
        fontToggle.text = if (largeFont) "Aa✓" else "Aa"
        for (row in rows.values) {
            row.senderView.setTextSize(TypedValue.COMPLEX_UNIT_SP, captionSize)
            row.bodyView.setTextSize(TypedValue.COMPLEX_UNIT_SP, bodySize)
        }
    }

    private fun showSettingsDialog() {
        val account = workspace
        val accountLine = when {
            account != null -> "主站账户：${account.username.ifBlank { account.userId }} (${account.userId})"
            legacy != null -> "连接模式：兼容票据连接"
            else -> "主站账户：尚未登录"
        }
        val sessionLine = "当前会话：${client?.sessionId ?: MAIN_SESSION_ID}"
        val modelName = modelCatalog.firstOrNull { it.id == currentModelId }?.name ?: currentModelId
        val modelLine = "当前模型：$modelName"
        val planLine = currentUsage?.let { usage ->
            val quotaText = if (usage.used != null && usage.limit != null && usage.limit > 0) {
                val pct = ((usage.used / usage.limit) * 100).toInt().coerceIn(0, 100)
                if (usage.paid) "${money(usage.used)} / ${money(usage.limit)} ($pct%)"
                else "${count(usage.used)} / ${count(usage.limit)} 次 ($pct%)"
            } else {
                usage.remaining?.let { if (usage.paid) "剩余 ${money(it)}" else "剩余 ${count(it)} 次" } ?: "已同步"
            }
            "套餐与用量：${usage.planName} · $quotaText"
        } ?: "套餐与用量：${if (bearer != null) "点击刷新获取最新额度" else "登录后可查看"}"
        val fontLine = "字号模式：${if (largeFont) "大字号" else "标准字号"}"
        val hostLine = hostState.summary()

        val actions = mutableListOf<Pair<String, () -> Unit>>()
        if (bearer == null && legacy == null) {
            actions.add("使用 SCA 账户登录" to { startDeviceLogin() })
        } else {
            actions.add("切换到主对话 (main)" to { openSession(MingSession(MAIN_SESSION_ID, MAIN_SESSION_TITLE)) })
            actions.add("切换对话模型 ($modelName)" to { chooseModel() })
            if (bearer != null) actions.add("刷新主站套餐与用量" to { refreshAccountUsage() })
            actions.add("选择桌面电脑" to { chooseHost() })
            actions.add("重新连接会话" to { if (client != null) client?.connect() else retryWorkspace() })
        }
        actions.add((if (largeFont) "切换为标准字号" else "切换为大字号") to {
            largeFont = !largeFont
            prefs.edit().putBoolean("large_font", largeFont).apply()
            applyFontSize()
        })
        actions.add("检查铭荼更新（版本 ${BuildConfig.VERSION_NAME}）" to { checkUpdate() })
        if (bearer != null || legacy != null) {
            actions.add("退出当前账户" to { clearAccount("已退出 SCA 账户") })
        }

        val summary = "$accountLine\n$sessionLine\n$hostLine\n$modelLine\n$planLine\n$fontLine"
        val container = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20f), dp(12f), dp(20f), dp(4f))
            addView(TextView(this@MainActivity).apply {
                text = summary
                setTextColor(0xff21252b.toInt())
                setTextSize(TypedValue.COMPLEX_UNIT_SP, if (largeFont) 16f else 14f)
                setPadding(0, 0, 0, dp(10f))
            })
        }
        val dialog = AlertDialog.Builder(this)
            .setTitle("账户与设置")
            .setView(container)
            .setNegativeButton("关闭", null)
            .create()
        for ((label, action) in actions) {
            container.addView(Button(this).apply {
                text = label
                isAllCaps = false
                setOnClickListener {
                    dialog.dismiss()
                    action()
                }
            })
        }
        dialog.show()
    }

    private fun runAccountJob(action: suspend () -> Unit) {
        if (accountJob?.isActive == true) return
        login.isEnabled = false
        logout.isEnabled = false
        accountJob = lifecycleScope.launch {
            try {
                action()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (expired: ScaLoginExpired) {
                resetAccount(expired.message.orEmpty())
            } catch (error: IOException) {
                val msg = error.message ?: "暂时无法连接 SCA"
                status.text = msg
                showErrorBanner(msg)
            } catch (_: Exception) {
                val msg = "无法读取 SCA 登录状态，请重新授权"
                status.text = msg
                showErrorBanner(msg)
            } finally {
                login.isEnabled = true
                logout.isEnabled = true
                updateControls()
            }
        }
    }

    private fun startDeviceLogin() = runAccountJob {
        status.text = "正在向 SCA 申请设备授权"
        updatePetStatus(status.text.toString())
        sendError.visibility = View.GONE
        val device = sca.startDeviceLogin()
        status.text = "等待 SCA 授权"
        updatePetStatus(status.text.toString())
        val dialog = AlertDialog.Builder(this)
            .setTitle("登录 SCA")
            .setMessage("授权码 ${device.userCode}\n请在浏览器登录并确认设备授权。")
            .setPositiveButton("打开 SCA", null)
            .setNegativeButton("取消") { _, _ -> accountJob?.cancel() }
            .setOnCancelListener { accountJob?.cancel() }
            .show()
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            try {
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(device.verification.toString())))
                status.text = "等待 SCA 授权"
            } catch (_: ActivityNotFoundException) {
                status.text = "设备上没有可打开 SCA 的浏览器"
            }
        }
        try {
            while (SystemClock.elapsedRealtime() < device.expiresAt) {
                delay(device.interval)
                val result = try { sca.pollDevice(device) } catch (_: IOException) { continue }
                when (result.optString("status")) {
                    "approved" -> {
                        val token = result.getString("token").also { require(MingScaClient.isBearer(it)) }
                        dialog.dismiss()
                        legacy = null
                        clearTranscript()
                        bearer = token
                        updatePetStatus("SCA 授权成功")
                        prefs.edit().remove("access_token").remove("hub_url").apply()
                        try {
                            withContext(Dispatchers.IO + NonCancellable) { tokenStore.write(token) }
                        } catch (_: IOException) {
                            status.text = "无法保存 SCA 登录，请检查设备存储"
                        }
                        loadWorkspace()
                        return@runAccountJob
                    }
                    "expired" -> break
                    "denied" -> throw IOException("SCA 授权已拒绝")
                }
            }
            status.text = "SCA 授权码已过期，请重新登录"
            showErrorBanner("SCA 授权码已过期，请重新登录")
        } finally {
            dialog.dismiss()
            if (bearer == null && status.text == "等待 SCA 授权") status.text = "已退出设备授权"
        }
    }

    private fun retryWorkspace() = runAccountJob { loadWorkspace() }

    private fun normalizeSessions(items: List<MingSession>): List<MingSession> {
        val mainEntry = items.firstOrNull { it.id == MAIN_SESSION_ID }
        val mainTitle = mainEntry?.title?.trim()?.takeUnless {
            it.isBlank() || it == "新的对话" || it == "新会话" || it == "主会话" || it == "主对话"
        } ?: MAIN_SESSION_TITLE
        val mainSession = MingSession(MAIN_SESSION_ID, mainTitle)
        return listOf(mainSession) + items.filter { it.id != MAIN_SESSION_ID }
    }

    private suspend fun loadWorkspace() {
        status.text = "正在连接 SCA 工作区…"
        updatePetStatus(status.text.toString())
        sendError.visibility = View.GONE
        val items = try {
            normalizeSessions(withHubAccess(sca::sessions))
        } catch (expired: ScaLoginExpired) {
            throw expired
        } catch (_: Exception) {
            listOf(MingSession(MAIN_SESSION_ID, MAIN_SESSION_TITLE))
        }
        refreshAccountUsage()
        val mainSession = items.firstOrNull { it.id == MAIN_SESSION_ID } ?: MingSession(MAIN_SESSION_ID, MAIN_SESSION_TITLE)
        openSession(mainSession)
    }

    private suspend fun getAccess(): ImAccess = ticketLock.withLock {
        legacy?.let { return@withLock it }
        val current = bearer ?: throw ScaLoginExpired()
        val epoch = accountChange
        val active = workspace
        if (active?.access?.expiresAt?.let { it - SystemClock.elapsedRealtime() > 30_000 } == true) return@withLock active.access
        val renewed = sca.exchange(current)
        if (epoch != accountChange) throw CancellationException()
        if (active != null && active.userId != renewed.userId) throw ScaLoginExpired()
        workspace = renewed
        renewed.access
    }

    private fun selectSession() = runSessionsJob {
        val items = normalizeSessions(withHubAccess(sca::sessions))
        val epoch = accountChange
        val labels = items.map { if (it.id == MAIN_SESSION_ID) "${it.title} (主对话 main)" else it.title }.toTypedArray()
        AlertDialog.Builder(this).setTitle("切换会话")
            .setItems(labels) { _, index ->
                if (epoch == accountChange) openSession(items[index])
            }.show()
    }

    private fun createSession() = runSessionsJob { openSession(withHubAccess(sca::createSession)) }

    private suspend fun <T> withHubAccess(action: suspend (ImAccess) -> T): T {
        val access = getAccess()
        return try {
            action(access)
        } catch (_: ImTicketRejected) {
            if (access.expiresAt == null) throw ScaLoginExpired()
            invalidateTicket(access)
            action(getAccess())
        }
    }

    private fun invalidateTicket(rejected: ImAccess) {
        val current = workspace ?: return
        if (current.access == rejected) workspace = current.copy(access = rejected.copy(expiresAt = 0))
    }

    private fun runSessionsJob(action: suspend () -> Unit) {
        if (sessionsJob?.isActive == true) return
        sessionsJob = lifecycleScope.launch {
            try { action() }
            catch (cancelled: CancellationException) { throw cancelled }
            catch (expired: ScaLoginExpired) { clearAccount(expired.message.orEmpty()) }
            catch (error: IOException) {
                val msg = error.message ?: "会话操作失败"
                status.text = msg
                showErrorBanner(msg)
            }
            catch (_: Exception) {
                status.text = "会话数据格式无效"
                showErrorBanner("会话数据格式无效")
            }
        }
    }

    private fun showErrorBanner(text: String) {
        if (text.isBlank()) {
            sendError.visibility = View.GONE
        } else {
            sendError.text = text
            sendError.visibility = View.VISIBLE
            updatePetStatus(text)
        }
    }

    private fun updatePetStatus(label: String) {
        currentPetStatus = label.ifBlank { "可以开始" }
        currentPetPhase = petPhaseForStatus(currentPetStatus)
        petDockStatus.text = currentPetStatus
        petDockImage.setImageResource(when (currentPetPhase) {
            PetPhase.IDLE, PetPhase.OFFLINE -> R.drawable.ming_pet_idle
            PetPhase.THINKING -> R.drawable.ming_pet_thinking
            PetPhase.WORKING -> R.drawable.ming_pet_working
            PetPhase.WAITING -> R.drawable.ming_pet_waiting
            PetPhase.COMPLETED -> R.drawable.ming_pet_completed
            PetPhase.FAILED -> R.drawable.ming_pet_failed
        })
        petDock.contentDescription = "铭荼状态：$currentPetStatus。打开活动与主机状态"
        petDock.visibility = View.VISIBLE
    }

    private fun showPetStatusDialog() {
        val session = client?.sessionId ?: MAIN_SESSION_ID
        val activity = when {
            sendError.visibility == View.VISIBLE -> "问题：${sendError.text}"
            runStatus.visibility == View.VISIBLE -> "当前活动：${runStatus.text}"
            else -> "当前活动：${status.text}"
        }
        val host = if (hostState.availability == HostAvailability.UNSUPPORTED) {
            "运行主机：此连接方式暂不提供主机状态"
        } else {
            "运行主机：${hostState.summary()}"
        }
        val account = workspace?.let { "SCA 账户：${it.username.ifBlank { it.userId }}" }
            ?: if (legacy != null) "账户：兼容连接" else "SCA 账户：未登录"
        val details = "$account\n会话：$session\n$host\n$activity"
        AlertDialog.Builder(this)
            .setTitle("铭荼 · $currentPetStatus")
            .setMessage(details)
            .setPositiveButton(if (bearer == null && legacy == null) "登录 SCA" else "查看设置") { _, _ ->
                if (bearer == null && legacy == null) startDeviceLogin() else showSettingsDialog()
            }
            .setNegativeButton("关闭", null)
            .show()
    }

    private fun showWorkspaceDialog(fileId: String? = null) {
        if (bearer == null && legacy == null) {
            showErrorBanner("请先登录 SCA 账户，再查看资讯、点子、目标和资源库")
            startDeviceLogin()
            return
        }
        workspaceJob?.cancel()
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16f), dp(8f), dp(16f), dp(12f))
        }
        val statusLine = TextView(this).apply {
            setTextColor(0xff68707a.toInt())
            setTextSize(TypedValue.COMPLEX_UNIT_SP, if (largeFont) 16f else 13f)
            setPadding(0, 0, 0, dp(8f))
        }
        content.addView(statusLine)
        val list = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        content.addView(list)
        val scroll = ScrollView(this).apply { addView(content) }
        val dialog = AlertDialog.Builder(this)
            .setTitle("个人工作区")
            .setView(scroll)
            .setPositiveButton("刷新", null)
            .setNegativeButton("关闭", null)
            .create()
        dialog.setOnShowListener {
            dialog.window?.setLayout((resources.displayMetrics.widthPixels * 0.94f).toInt(),
                (resources.displayMetrics.heightPixels * 0.82f).toInt())
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                loadWorkspaceSnapshot(dialog, statusLine, list)
            }
        }
        dialog.show()
        loadWorkspaceSnapshot(dialog, statusLine, list, fileId)
    }

    private fun loadWorkspaceSnapshot(dialog: AlertDialog, statusLine: TextView, list: LinearLayout, fileId: String? = null) {
        if (workspaceJob?.isActive == true) return
        statusLine.text = "正在读取资讯、点子、目标和资源库…"
        workspaceJob = lifecycleScope.launch {
            try {
                val snapshot = withHubAccess(sca::workspace)
                if (!dialog.isShowing) return@launch
                renderWorkspace(snapshot, statusLine, list, dialog)
                fileId?.let { id ->
                    list.post {
                        list.findViewWithTag<View>(id)?.let { card ->
                            card.requestRectangleOnScreen(android.graphics.Rect(0, 0, card.width, card.height), true)
                        }
                    }
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (expired: ScaLoginExpired) {
                statusLine.text = expired.message
                showErrorBanner(expired.message.orEmpty())
            } catch (error: Exception) {
                statusLine.text = error.message ?: "工作区暂时无法读取"
            }
        }
    }

    private fun renderWorkspace(
        snapshot: WorkspaceSnapshot,
        statusLine: TextView,
        list: LinearLayout,
        dialog: AlertDialog
    ) {
        statusLine.text = if (snapshot.relayOnline) "运行主机在线 · 工作区已同步" else "运行主机暂未连接 · 显示最近同步的快照"
        list.removeAllViews()

        val feedItems = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        if (snapshot.editions.isEmpty()) addWorkspaceEmpty(feedItems, "还没有资讯")
        snapshot.editions.forEach { edition ->
            val details = buildString {
                if (edition.date.isNotBlank()) append(edition.date).append(" · ")
                append(edition.unitCount).append(" 条内容")
                if (edition.status.isNotBlank()) append(" · ").append(edition.status)
                edition.units.forEach { unit ->
                    append("\n\n").append(if (unit.read) "已读 · " else "未读 · ").append(unit.title)
                    if (unit.summary.isNotBlank()) append("\n").append(unit.summary)
                    unit.sources.forEach { source -> append("\n来源：").append(source.title).append(" · ").append(source.url) }
                }
            }
            val actions = mutableListOf<Pair<String, () -> Unit>>()
            edition.units.forEach { unit ->
                if (!unit.read) actions += "标为已读 · ${unit.title.take(10)}" to {
                    sendWorkspaceAction("feed.read", JSONObject().put("editionId", edition.id).put("unitId", unit.id), dialog, statusLine, list)
                }
                actions += (if (unit.saved) "取消收藏 · ${unit.title.take(10)}" else "收藏 · ${unit.title.take(10)}") to {
                    sendWorkspaceAction("feed.react", JSONObject().put("editionId", edition.id)
                        .put("unitId", unit.id).put("saved", !unit.saved), dialog, statusLine, list)
                }
            }
            addWorkspaceCard(feedItems, edition.title, details, actions)
        }
        addWorkspaceSection(list, "资讯", feedItems)

        val ideaItems = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        if (snapshot.ideas.isEmpty()) addWorkspaceEmpty(ideaItems, "还没有新点子")
        snapshot.ideas.forEach { idea ->
            val actions = if (idea.status == "available") listOf(
                "立即执行" to { sendWorkspaceAction("idea.accept", JSONObject().put("id", idea.id).put("mode", "run"), dialog, statusLine, list) },
                "加入目标" to { sendWorkspaceAction("idea.accept", JSONObject().put("id", idea.id).put("mode", "goal"), dialog, statusLine, list) },
                "忽略" to { sendWorkspaceAction("idea.dismiss", JSONObject().put("id", idea.id), dialog, statusLine, list) }
            ) else emptyList()
            addWorkspaceCard(ideaItems, idea.title, listOf(idea.summary, idea.status).filter(String::isNotBlank).joinToString(" · "), actions)
        }
        addWorkspaceSection(list, "点子", ideaItems)

        val goalItems = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        if (snapshot.goals.isEmpty()) addWorkspaceEmpty(goalItems, "还没有目标")
        snapshot.goals.forEach { goal ->
            val progress = if (goal.steps.isEmpty()) "" else
                "${goal.steps.count { it.status == "completed" }}/${goal.steps.size} 步完成\n" +
                    goal.steps.joinToString("\n") { step -> "${if (step.status == "completed") "✓" else "○"} ${step.title}" }
            val details = listOf(goal.summary, goal.status, goal.date, progress).filter(String::isNotBlank).joinToString(" · ")
            val actions = mutableListOf<Pair<String, () -> Unit>>()
            if (goal.status == "proposed") actions += "确认建立" to {
                sendWorkspaceAction("goal.confirm", JSONObject().put("id", goal.id), dialog, statusLine, list)
            }
            if (goal.status == "proposed") actions += "忽略提案" to {
                sendWorkspaceAction("goal.dismiss", JSONObject().put("id", goal.id), dialog, statusLine, list)
            }
            if (goal.status == "active" || goal.status == "paused") goal.steps.filter { it.status != "completed" }.take(2).forEach { step ->
                actions += "完成 · ${step.title.take(8)}" to {
                    sendWorkspaceAction("goal.step", JSONObject().put("id", goal.id).put("stepId", step.id)
                        .put("status", "completed"), dialog, statusLine, list)
                }
            }
            addWorkspaceCard(goalItems, goal.title, details, actions)
        }
        addWorkspaceSection(list, "目标", goalItems)

        val resourceItems = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        if (snapshot.resources.isEmpty()) addWorkspaceEmpty(resourceItems, "资源库还是空的")
        snapshot.resources.forEach { resource ->
            val file = resource.file
            val source = resource.sessionId
            if (file != null && source != null) {
                resourceItems.addView(fileCard(source, file, showLibrary = false))
                return@forEach
            }
            val details = listOf(resource.type, resource.summary, resource.status).filter(String::isNotBlank).joinToString(" · ")
            val action = "${if (resource.pinned) "取消置顶" else "置顶"}资源" to {
                sendWorkspaceAction("resource.pin", JSONObject().put("id", resource.id)
                    .put("pinned", !resource.pinned), dialog, statusLine, list)
            }
            addWorkspaceCard(resourceItems, resource.title, details, listOf(action))
        }
        addWorkspaceSection(list, "资源库", resourceItems)

        val actionItems = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        if (snapshot.actions.isEmpty()) addWorkspaceEmpty(actionItems, "暂无待处理操作")
        snapshot.actions.forEach { action ->
            val details = listOf(action.status, action.error).filter(String::isNotBlank).joinToString(" · ")
            addWorkspaceCard(actionItems, action.action, details)
        }
        addWorkspaceSection(list, "操作记录", actionItems)
    }

    private fun addWorkspaceSection(parent: LinearLayout, title: String, body: View) {
        parent.addView(TextView(this).apply {
            text = title
            setTextColor(0xff21252b.toInt())
            setTextSize(TypedValue.COMPLEX_UNIT_SP, if (largeFont) 18f else 15f)
            typeface = Typeface.DEFAULT_BOLD
            setPadding(0, dp(12f), 0, dp(5f))
        })
        parent.addView(body)
    }

    private fun addWorkspaceEmpty(parent: LinearLayout, text: String) {
        parent.addView(TextView(this).apply {
            this.text = text
            setTextColor(0xff68707a.toInt())
            setTextSize(TypedValue.COMPLEX_UNIT_SP, if (largeFont) 16f else 13f)
            setPadding(dp(10f), dp(8f), dp(10f), dp(8f))
        })
    }

    private fun addWorkspaceCard(
        parent: LinearLayout,
        title: String,
        summary: String,
        actions: List<Pair<String, () -> Unit>> = emptyList()
    ) {
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(12f), dp(9f), dp(12f), dp(8f))
            background = roundedBox(0xffffffff.toInt(), 0xffe2e5ea.toInt(), 8f)
            nestedCorners.add(this, dp(8f).toFloat())
            val margin = dp(4f)
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT).apply { bottomMargin = margin }
        }
        card.addView(TextView(this).apply {
            text = title
            setTextColor(0xff21252b.toInt())
            setTextSize(TypedValue.COMPLEX_UNIT_SP, if (largeFont) 17f else 14f)
            typeface = Typeface.DEFAULT_BOLD
        })
        if (summary.isNotBlank()) card.addView(TextView(this).apply {
            text = summary
            autoLinkMask = Linkify.WEB_URLS
            linksClickable = true
            setTextColor(0xff68707a.toInt())
            setTextSize(TypedValue.COMPLEX_UNIT_SP, if (largeFont) 15f else 12f)
            setPadding(0, dp(3f), 0, 0)
        })
        if (actions.isNotEmpty()) {
            val controls = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.END
            }
            actions.forEach { (label, action) ->
                controls.addView(Button(this).apply {
                    text = label
                    isAllCaps = false
                    minHeight = dp(40f)
                    setOnClickListener { action() }
                })
            }
            card.addView(controls)
        }
        parent.addView(card)
    }

    private fun sendWorkspaceAction(
        action: String,
        payload: JSONObject,
        dialog: AlertDialog,
        statusLine: TextView,
        list: LinearLayout
    ) {
        if (workspaceJob?.isActive == true) return
        workspaceJob = lifecycleScope.launch {
            try {
                val result = withHubAccess { sca.workspaceAction(it, action, payload) }
                if (dialog.isShowing) {
                    val outcome = if (result.status == "failed") result.error.ifBlank { "操作失败" }
                        else "已提交操作，状态：${result.status}"
                    Toast.makeText(this@MainActivity, outcome, Toast.LENGTH_SHORT).show()
                    workspaceJob = null
                    loadWorkspaceSnapshot(dialog, statusLine, list)
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                if (dialog.isShowing) Toast.makeText(this@MainActivity, error.message ?: "工作区操作失败", Toast.LENGTH_LONG).show()
            } finally {
                updateControls()
            }
        }
    }

    private fun openSession(session: MingSession) {
        clearTranscript()
        val displayTitle = if (session.id == MAIN_SESSION_ID) "${session.title} (main)" else session.title
        sessions.text = displayTitle
        titleView.text = if (session.id == MAIN_SESSION_ID) "铭荼 · 主对话 (main)" else "铭荼 · ${session.title}"
        val account = workspace
        val userKey = account?.userId
        prefs.edit().putString(if (userKey == null) "session_id" else "session_$userKey", session.id).apply()
        currentModelId = prefs.getString(modelPreferenceKey(userKey, session.id), "auto") ?: "auto"
        currentUsage?.let { currentModelId = defaultModelId(modelCatalog, currentModelId, !it.paid) }
        client = MingImClient(session.id, ::getAccess, ::invalidateTicket, object : MingImClient.Listener {
            override fun onState(state: String) {
                status.text = state
                if (state == MingImClient.ONLINE || state == MingImClient.WAITING) {
                    if (session.id == MAIN_SESSION_ID && hostState.availability != HostAvailability.UNSUPPORTED) refreshHosts()
                    if (workspace != null && accountSummary.text.toString().let { !it.startsWith("账户 ") && it != "正在读取主站套餐…" }) {
                        val currentUsageVal = currentUsage
                        if (currentUsageVal != null) renderUsage(currentUsageVal)
                        else accountSummary.text = "${accountPrefix()}${accountSummary.text}"
                    }
                    if (sendError.text.toString().contains("连接") || sendError.text.toString().contains("重连")) {
                        sendError.visibility = View.GONE
                    }
                }
                if (sendError.visibility != View.VISIBLE) updatePetStatus(state)
            }
            override fun onError(message: String) {
                status.text = message
                showErrorBanner(message)
            }
            override fun onMessageRejected(id: String, text: String, reason: String) {
                showErrorBanner(reason)
                val row = rows.remove(id)
                if (message.text.isEmpty() && row?.files.isNullOrEmpty()) {
                    row?.let { transcript.removeView(it.container) }
                    message.setText(text)
                    message.setSelection(message.length())
                } else if (row != null) {
                    row.senderView.text = "我 · 发送失败"
                    row.bodyView.text = text
                    if (row.files.isNotEmpty() && message.text.isEmpty()) {
                        message.setText(text)
                        message.setSelection(message.length())
                        showErrorBanner("$reason 已保留附件卡片，你可以下载后重新添加。")
                    }
                }
                if (session.id == MAIN_SESSION_ID) refreshHosts()
            }
            override fun onMessage(message: MingMessage) {
                if (message.sender != "user" && message.text.isNotBlank()) {
                    updatePetStatus("已完成回复")
                }
                showMessage(message)
            }
            override fun onHosts(value: JSONObject) { applyHosts(MingHostState.parse(value)) }
            override fun onPresence() { if (hostState.availability != HostAvailability.UNSUPPORTED) refreshHosts() }
            override fun onLoginExpired() { clearAccount("SCA 登录已过期，请重新授权") }
            override fun onRunState(runId: String?, running: Boolean, label: String) {
                stop.isEnabled = running
                showRunStatus(label)
                if (sendError.visibility != View.VISIBLE) {
                    updatePetStatus(label.ifBlank { if (running) "正在执行" else "可以开始" })
                }
            }
        })
        updateControls()
        renderHosts()
        client?.connect()
        if (session.id == MAIN_SESSION_ID) refreshHosts()
    }

    private fun clearTranscript() {
        fileJob?.cancel()
        fileJob = null
        pickerClient = null
        selectedFiles.clear()
        renderAttachmentDraft()
        client?.close()
        client = null
        rows.clear()
        transcript.removeAllViews()
        message.text.clear()
        stop.isEnabled = false
        showRunStatus("")
        sendError.visibility = View.GONE
        updatePetStatus("已断开")
        sessions.text = "切换会话"
    }

    private fun showRunStatus(label: String) {
        runStatus.text = label
        runStatus.visibility = if (label.isBlank()) View.GONE else View.VISIBLE
        if (sendError.visibility != View.VISIBLE) {
            updatePetStatus(label.ifBlank { if (client == null) "已断开" else status.text.toString() })
        }
    }

    private fun clearAccount(label: String) = runAccountJob { resetAccount(label) }

    private suspend fun resetAccount(label: String) {
        accountChange++
        filePreviewDialog?.dismiss()
        sessionsJob?.cancel()
        usageJob?.cancel()
        usageJob = null
        currentUsage = null
        hostsJob?.cancel()
        hostState = MingHostState()
        renderHosts()
        modelCatalog = listOf(ScaModel("auto", "Auto", true))
        currentModelId = "auto"
        bearer = null
        workspace = null
        legacy = null
        clearTranscript()
        titleView.text = "铭荼 · 主对话 (main)"
        accountSummary.text = "登录后查看主站账户、套餐与用量"
        usageProgress.visibility = View.GONE
        usageCaption.visibility = View.GONE
        updateControls()
        prefs.edit().remove("access_token").remove("hub_url").apply()
        withContext(Dispatchers.IO + NonCancellable) { tokenStore.clear() }
        status.text = label
        updatePetStatus(label)
    }

    private fun accountPrefix(): String {
        val user = workspace?.username?.takeIf { it.isNotBlank() } ?: workspace?.userId
        return if (user != null) "账户 $user · " else ""
    }

    private fun refreshAccountUsage() {
        val token = bearer ?: return
        usageJob?.cancel()
        val epoch = accountChange
        accountSummary.text = "${accountPrefix()}正在读取主站套餐…"
        refreshUsage.isEnabled = false
        usageJob = lifecycleScope.launch {
            try {
                val usage = sca.usage(token)
                if (epoch != accountChange) return@launch
                currentUsage = usage
                val models = try {
                    sca.models(token)
                } catch (expired: ScaLoginExpired) {
                    throw expired
                } catch (_: Exception) {
                    modelCatalog
                }
                if (epoch != accountChange) return@launch
                modelCatalog = models
                currentModelId = defaultModelId(modelCatalog, currentModelId, !usage.paid)
                updateModelButton()
                renderUsage(usage)
            } catch (expired: ScaLoginExpired) {
                if (epoch == accountChange) resetAccount(expired.message.orEmpty())
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                if (epoch == accountChange) {
                    accountSummary.text = currentUsage?.let { "${accountPrefix()}${it.planName} · 用量暂不可用" }
                        ?: "${accountPrefix()}主站套餐用量暂不可用"
                    usageProgress.progress = 0
                    usageProgress.visibility = View.VISIBLE
                    usageCaption.text = "点击「刷新套餐」重试获取最新额度"
                    usageCaption.visibility = View.VISIBLE
                }
            } finally {
                if (epoch == accountChange) {
                    refreshUsage.isEnabled = bearer != null
                }
            }
        }
    }

    private fun renderUsage(usage: ScaUsage) {
        accountSummary.text = "${accountPrefix()}${usage.planName}"
        val used = usage.used
        val limit = usage.limit
        if (used != null && limit != null && limit > 0) {
            val percent = ((used / limit) * 100).toInt().coerceIn(0, 100)
            usageProgress.progress = percent
            usageProgress.contentDescription = "套餐额度已用 $percent%"
            usageProgress.visibility = View.VISIBLE
            usageCaption.text = if (usage.paid) {
                "已用 ${money(used)} / ${money(limit)} · 剩余 ${money(usage.remaining ?: (limit - used).coerceAtLeast(0.0))}"
            } else {
                "本月已用 ${count(used)} / ${count(limit)} 次 · 剩余 ${count(usage.remaining ?: (limit - used).coerceAtLeast(0.0))} 次"
            }
        } else {
            usageProgress.progress = 0
            usageProgress.visibility = View.VISIBLE
            usageCaption.text = usage.remaining?.let {
                if (usage.paid) "剩余 ${money(it)}" else "本月剩余 ${count(it)} 次"
            } ?: "主站未返回可展示的额度上限"
        }
        usage.autoFreeRemaining?.let { usageCaption.append(" · Auto 免费 ${it} 次") }
        if (usage.remaining != null && usage.remaining <= 0.0) {
            usageCaption.append("\n当前额度已用完，请前往 SCA 主站查看用量和重置时间，或切换可用模型。")
        }
        usageCaption.visibility = View.VISIBLE
    }

    private fun chooseModel() {
        val selectedIndex = modelCatalog.indexOfFirst { it.id == currentModelId }.coerceAtLeast(0)
        val adapter = object : ArrayAdapter<ScaModel>(this, android.R.layout.simple_list_item_single_choice, modelCatalog) {
            override fun isEnabled(position: Int): Boolean = getItem(position)?.available == true

            override fun getView(position: Int, convertView: View?, parent: android.view.ViewGroup): View {
                val view = super.getView(position, convertView, parent)
                val model = getItem(position) ?: return view
                (view as? TextView)?.apply {
                    val subtitle = modelPriceSubtitle(model)
                    isSingleLine = false
                    ellipsize = null
                    layoutParams = layoutParams.apply { height = android.view.ViewGroup.LayoutParams.WRAP_CONTENT }
                    minimumHeight = (52 * resources.displayMetrics.density).toInt()
                    val inset = (8 * resources.displayMetrics.density).toInt()
                    setPadding(paddingLeft, inset, paddingRight, inset)
                    text = if (subtitle.isEmpty()) model.name else SpannableString(model.name + "\n" + subtitle).apply {
                        setSpan(RelativeSizeSpan(0.82f), model.name.length + 1, length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
                    }
                    alpha = if (model.available) 1f else 0.48f
                }
                return view
            }
        }
        AlertDialog.Builder(this)
            .setTitle("当前会话模型")
            .setSingleChoiceItems(adapter, selectedIndex) { dialog, index ->
                val model = modelCatalog[index]
                if (!model.available) return@setSingleChoiceItems
                currentModelId = model.id
                val account = workspace
                val sessionId = client?.sessionId ?: MAIN_SESSION_ID
                prefs.edit().putString(modelPreferenceKey(account?.userId, sessionId), currentModelId).apply()
                updateModelButton()
                dialog.dismiss()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun modelPreferenceKey(userId: String?, sessionId: String) =
        if (userId.isNullOrBlank()) "model_default_$sessionId" else "model_${userId}_$sessionId"

    private fun updateModelButton() {
        val model = modelCatalog.firstOrNull { it.id == currentModelId }
        selectModel.text = "模型：${model?.name ?: "Auto"}"
        val loggedIn = bearer != null || legacy != null
        selectModel.visibility = if (loggedIn) View.VISIBLE else View.GONE
        selectModel.isEnabled = loggedIn && modelCatalog.any { it.available }
        mainSessionBtn.visibility = if (loggedIn) View.VISIBLE else View.GONE
        mainSessionBtn.isEnabled = loggedIn && client?.sessionId != MAIN_SESSION_ID
    }

    private fun money(value: Double): String = NumberFormat.getCurrencyInstance(Locale.CHINA).format(value)

    private fun count(value: Double): String = if (value % 1.0 == 0.0) {
        value.toLong().toString()
    } else {
        String.format(Locale.CHINA, "%.1f", value)
    }

    private fun updateControls() {
        val authorized = workspace != null || legacy != null || bearer != null
        login.visibility = if (bearer == null && legacy == null) View.VISIBLE else View.GONE
        login.text = "登录 SCA"
        reconnect.visibility = if (bearer != null || legacy != null) View.VISIBLE else View.GONE
        logout.visibility = if (bearer != null || legacy != null) View.VISIBLE else View.GONE
        accountPanel.visibility = if (bearer != null || legacy != null) View.VISIBLE else View.GONE
        refreshUsage.visibility = if (bearer != null) View.VISIBLE else View.GONE
        refreshUsage.isEnabled = bearer != null && usageJob?.isActive != true
        workspaceOpen.visibility = if (authorized) View.VISIBLE else View.GONE
        workspaceOpen.isEnabled = authorized && workspaceJob?.isActive != true
        updateModelButton()
        send.isEnabled = client != null && fileJob?.isActive != true
        attach.isEnabled = send.isEnabled && legacy == null
        sessions.isEnabled = authorized
        newSession.isEnabled = authorized
    }

    private fun renderAttachmentDraft() {
        attachmentDraft.text = selectedFiles.joinToString(" · ") { it.name }
        attachmentDraft.visibility = if (selectedFiles.isEmpty()) View.GONE else View.VISIBLE
    }

    private fun sendWithAttachments() {
        val transport = client ?: return
        val selected = selectedFiles.toList()
        val raw = message.text.toString()
        if (raw.isBlank() && selected.isEmpty()) return
        if (transport.sessionId == MAIN_SESSION_ID && selected.isEmpty() && !hostState.canSendMain) {
            showErrorBanner(hostState.summary())
            return
        }
        val model = currentModelId
        val host = hostState.defaultHostId.takeIf { transport.sessionId == MAIN_SESSION_ID }
        send.isEnabled = false
        attach.isEnabled = false
        val job = lifecycleScope.launch(start = CoroutineStart.LAZY) {
            try {
                if (selected.isNotEmpty()) showRunStatus("正在上传附件…")
                val uploaded = selected.map { file ->
                    withHubAccess { files.upload(it, transport.sessionId, host, file, cacheDir) }
                }
                if (client !== transport) return@launch
                val text = raw.ifBlank { "请查看这些附件。" }
                val id = transport.sendText(text, model, uploaded)
                if (id != null) {
                    showRunStatus(if (uploaded.isNotEmpty() && status.text == MingImClient.WAITING)
                        "附件已上传 · 等待运行主机" else "")
                    sendError.visibility = View.GONE
                    showMessage(MingMessage(0, id, "user", text, id, uploaded))
                    if (message.text.toString() == raw) message.text.clear()
                    selectedFiles.removeAll(selected.toSet())
                    renderAttachmentDraft()
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                showErrorBanner(error.message ?: "无法发送附件，请重试")
            } finally {
                if (client === transport) {
                    fileJob = null
                    updateControls()
                }
            }
        }
        fileJob = job
        job.start()
    }

    private fun useFile(selection: FileSelection, destination: Uri? = null) {
        lifecycleScope.launch {
            if (selection.account != accountChange) return@launch
            var cached: File? = null
            var handedToViewer = false
            try {
                val entry = selection.file
                val directory = File(cacheDir, "shared-files/${UUID.randomUUID()}").apply { mkdirs() }
                val target = File(directory, entry.name)
                cached = target
                val pending = withContext(Dispatchers.IO) { File.createTempFile("ming-file-", ".tmp", directory) }
                try {
                    withHubAccess { files.download(it, selection.session, entry, pending) }
                    withContext(Dispatchers.IO) {
                        if (!pending.renameTo(target)) throw IOException("无法保存附件")
                    }
                } finally {
                    pending.delete()
                }
                if (selection.account != accountChange) return@launch
                if (destination != null) {
                    withContext(Dispatchers.IO) {
                        val output = contentResolver.openOutputStream(destination, "wt") ?: throw IOException("无法保存附件")
                        output.use { stream -> target.inputStream().use { it.copyTo(stream) } }
                    }
                    Toast.makeText(this@MainActivity, "已下载", Toast.LENGTH_SHORT).show()
                } else {
                    previewFile(entry, target, selection.account)
                    handedToViewer = selection.account == accountChange
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                showErrorBanner(if (error is ActivityNotFoundException) "设备缺少可用的预览应用，可先下载" else error.message ?: "附件暂不可用")
            } finally {
                if (!handedToViewer) cached?.let { it.delete(); it.parentFile?.delete() }
            }
        }
    }

    private suspend fun previewFile(entry: MingFile, cached: File, account: Int) {
        fun show(builder: AlertDialog.Builder) {
            if (account != accountChange || isFinishing) return
            filePreviewDialog?.dismiss()
            filePreviewDialog = builder.show()
        }
        if (entry.mimeType.startsWith("image/") && android.os.Build.VERSION.SDK_INT >= 28) {
            val drawable = withContext(Dispatchers.IO) {
                ImageDecoder.decodeDrawable(ImageDecoder.createSource(cached)) { decoder, info, _ ->
                    val longest = maxOf(info.size.width, info.size.height)
                    decoder.setTargetSampleSize(maxOf(1, (longest + 1199) / 1200))
                }
            }
            val image = ImageView(this).apply {
                adjustViewBounds = true
                contentDescription = entry.name
                setImageDrawable(drawable)
            }
            show(AlertDialog.Builder(this).setTitle(entry.name).setView(image).setPositiveButton("关闭", null))
        } else if (entry.mimeType == "application/pdf") {
            val (bitmap, count) = withContext(Dispatchers.IO) {
                val descriptor = ParcelFileDescriptor.open(cached, ParcelFileDescriptor.MODE_READ_ONLY)
                descriptor.use {
                    PdfRenderer(it).use { pdf ->
                        if (pdf.pageCount < 1) throw IOException("PDF 中没有可预览的页面")
                        pdf.openPage(0).use { page ->
                            val longest = maxOf(page.width, page.height).coerceAtLeast(1)
                            val width = (page.width.toLong() * 1200 / longest).toInt().coerceAtLeast(1)
                            val height = (page.height.toLong() * 1200 / longest).toInt().coerceAtLeast(1)
                            val image = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
                            image.eraseColor(android.graphics.Color.WHITE)
                            page.render(image, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                            image to pdf.pageCount
                        }
                    }
                }
            }
            val image = ImageView(this).apply {
                adjustViewBounds = true
                contentDescription = "${entry.name} · 第 1 页，共 $count 页"
                setImageBitmap(bitmap)
            }
            val scroll = ScrollView(this).apply { addView(image) }
            show(AlertDialog.Builder(this).setTitle("${entry.name} · 1 / $count").setView(scroll)
                .setPositiveButton("关闭", null)
                .setNeutralButton("打开完整 PDF") { _, _ ->
                    if (account == accountChange) try { openFile(entry, cached) }
                    catch (_: ActivityNotFoundException) { showErrorBanner("设备缺少 PDF 阅读器，仍可下载完整文件") }
                })
        } else if (entry.mimeType.startsWith("video/")) {
            val video = VideoView(this).apply {
                layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(280f))
                setMediaController(MediaController(this@MainActivity).also { it.setAnchorView(this) })
                setVideoPath(cached.absolutePath)
                setOnPreparedListener { seekTo(1); start() }
            }
            val body = LinearLayout(this).apply { addView(video) }
            show(AlertDialog.Builder(this).setTitle(entry.name).setView(body).setPositiveButton("关闭", null)
                .setOnDismissListener { video.stopPlayback() })
        } else {
            if (account == accountChange) openFile(entry, cached)
        }
    }

    private fun openFile(entry: MingFile, cached: File) {
        val uri = FileProvider.getUriForFile(this, "$packageName.updates", cached)
        startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, entry.mimeType)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION))
    }

    private fun loadThumbnail(image: ImageView, selection: FileSelection) {
        lifecycleScope.launch {
            try {
                thumbnailSlots.withPermit {
                    if (!image.isAttachedToWindow || selection.account != accountChange) return@withPermit
                    val temp = withContext(Dispatchers.IO) { File.createTempFile("ming-thumb-", ".tmp", cacheDir) }
                    try {
                        withHubAccess { files.download(it, selection.session, selection.file, temp) }
                        val bitmap = withContext(Dispatchers.IO) {
                            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                            BitmapFactory.decodeFile(temp.absolutePath, bounds)
                            if (bounds.outWidth < 1 || bounds.outHeight < 1) return@withContext null
                            var sample = 1
                            while (maxOf(bounds.outWidth, bounds.outHeight) / sample > 360) sample *= 2
                            BitmapFactory.decodeFile(temp.absolutePath, BitmapFactory.Options().apply { inSampleSize = sample })
                        }
                        if (bitmap != null && selection.account == accountChange && image.isAttachedToWindow) {
                            image.setImageBitmap(bitmap)
                            image.visibility = View.VISIBLE
                        }
                    } finally {
                        temp.delete()
                    }
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                // The file card still offers preview and download.
            }
        }
    }

    private fun fileCard(sessionId: String, file: MingFile, showLibrary: Boolean = true): View = LinearLayout(this).apply {
        tag = file.id
        orientation = LinearLayout.VERTICAL
        background = roundedBox(0xffffffff.toInt(), 0xffe2e5ea.toInt(), 12f)
        nestedCorners.add(this, dp(12f).toFloat())
        setPadding(dp(10f), dp(5f), dp(10f), dp(5f))
        addView(TextView(context).apply { text = "${file.name} · ${String.format(Locale.CHINA, "%.1f", file.size / 1024.0)} KB" })
        val selection = FileSelection(sessionId, accountChange, file)
        if (file.mimeType.startsWith("image/") && file.size <= 5 * 1024 * 1024) {
            val thumbnail = ImageView(context).apply {
                layoutParams = LinearLayout.LayoutParams(dp(168f), dp(120f))
                scaleType = ImageView.ScaleType.FIT_CENTER
                visibility = View.GONE
                contentDescription = "预览 ${file.name}"
                setOnClickListener { useFile(selection) }
            }
            addView(thumbnail)
            post { loadThumbnail(thumbnail, selection) }
        }
        val actions = LinearLayout(context)
        if (file.mimeType.startsWith("image/") || file.mimeType.startsWith("video/") || file.mimeType == "application/pdf") {
            actions.addView(Button(context).apply { text = "预览"; setOnClickListener { useFile(selection) } })
        }
        actions.addView(Button(context).apply {
            text = "下载"
            setOnClickListener { savingFile = selection; saveFile.launch(file.name) }
        })
        addView(actions)
        if (showLibrary) addView(Button(context).apply {
            text = "在资源库查看"
            setOnClickListener { showWorkspaceDialog(file.id) }
        })
    }

    private fun showMessage(message: MingMessage) {
        val isUser = message.sender == "user"
        val senderLabel = if (isUser) "我" else "铭荼"
        val captionSize = if (largeFont) 14f else 12f
        val bodySize = if (largeFont) 18f else 16f
        val existingRow = rows[message.id]?.takeIf { it.files == message.files }
        if (existingRow == null) rows.remove(message.id)?.let { transcript.removeView(it.container) }
        val row = existingRow ?: run {
            val wrapper = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                gravity = if (isUser) Gravity.END else Gravity.START
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                ).apply {
                    topMargin = dp(4f)
                    bottomMargin = dp(6f)
                    if (isUser) marginStart = dp(44f) else marginEnd = dp(44f)
                }
            }
            val meta = TextView(this).apply {
                text = senderLabel
                setTextColor(0xff68707a.toInt())
                setTextSize(TypedValue.COMPLEX_UNIT_SP, captionSize)
                setPadding(dp(4f), 0, dp(4f), dp(2f))
            }
            val bubble = TextView(this).apply {
                setTextColor(0xff21252b.toInt())
                setTextSize(TypedValue.COMPLEX_UNIT_SP, bodySize)
                setLineSpacing(dp(2f).toFloat(), 1.15f)
                setPadding(dp(13f), dp(9f), dp(13f), dp(9f))
                background = if (isUser) {
                    roundedBox(0xffe7f1ec.toInt(), 0xffcdded5.toInt(), 12f)
                } else {
                    roundedBox(0xffffffff.toInt(), 0xffe2e5ea.toInt(), 12f)
                }
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT
                )
                typeface = Typeface.DEFAULT
            }
            wrapper.addView(meta)
            wrapper.addView(bubble)
            message.files.forEach { wrapper.addView(fileCard(client?.sessionId ?: MAIN_SESSION_ID, it)) }
            transcript.addView(wrapper)
            BubbleRow(wrapper, meta, bubble, message.sender, message.files).also { rows[message.id] = it }
        }
        row.senderView.text = senderLabel
        row.bodyView.text = message.text
        row.bodyView.visibility = if (message.text.isBlank()) View.GONE else View.VISIBLE
        row.bodyView.contentDescription = "$senderLabel：${message.text}"
        if (existingRow == null && ValueAnimator.areAnimatorsEnabled()) {
            row.container.alpha = 0f
            row.container.translationY = dp(6f).toFloat()
            row.container.animate().alpha(1f).translationY(0f).setDuration(180L).start()
        }
        // Respect the system "remove animations" setting.
        scroll.isSmoothScrollingEnabled = ValueAnimator.areAnimatorsEnabled()
        scroll.post { scroll.fullScroll(ScrollView.FOCUS_DOWN) }
    }

    private fun applyHosts(next: MingHostState) {
        hostState = next
        renderHosts()
    }

    private fun renderHosts() {
        val loggedIn = bearer != null || legacy != null
        hostStatus.visibility = if (loggedIn && client?.sessionId == MAIN_SESSION_ID) View.VISIBLE else View.GONE
        hostStatus.text = "${hostState.summary()}  ›"
        val warn = hostState.availability == HostAvailability.OK && !hostState.canSendMain
        hostStatus.setTextColor(if (warn) 0xff8f5818.toInt() else 0xff4b6b5d.toInt())
    }

    private fun refreshHosts() {
        if (bearer == null && legacy == null) return
        if (hostsJob?.isActive == true) return
        val epoch = accountChange
        hostsJob = lifecycleScope.launch {
            try {
                val next = withHubAccess(sca::hosts)
                if (epoch == accountChange) applyHosts(next)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: HostsUnsupported) {
                if (epoch == accountChange) applyHosts(MingHostState(HostAvailability.UNSUPPORTED))
            } catch (_: ScaLoginExpired) {
                // The account flow reports expiry; keep the last known routing.
            } catch (_: Exception) {
                if (epoch == accountChange) applyHosts(hostState.withAvailability(HostAvailability.OFFLINE))
            }
        }
    }

    private fun chooseHost() {
        if (bearer == null && legacy == null) {
            showErrorBanner("请先登录 SCA 账户")
            return
        }
        runSessionsJob {
            val epoch = accountChange
            val current = try { withHubAccess(sca::hosts) } catch (_: HostsUnsupported) {
                applyHosts(MingHostState(HostAvailability.UNSUPPORTED))
                showErrorBanner(hostState.summary())
                return@runSessionsJob
            }
            if (epoch != accountChange) return@runSessionsJob
            applyHosts(current)
            val desktops = current.desktops
            if (desktops.isEmpty()) showErrorBanner(current.summary())
            val labels = (desktops.map { host ->
                "${current.label(host)} · 桌面电脑 · ${if (host.online) "在线" else "离线"}"
            } + MingHostState.CLOUD_HOST_PLACEHOLDER).toTypedArray()
            val selected = desktops.indexOfFirst { it.id == current.defaultHostId }
            AlertDialog.Builder(this).setTitle("连接桌面电脑")
                .setSingleChoiceItems(labels, selected) { dialog, index ->
                    // The cloud placeholder has no real host id, so it never sends a selection request.
                    val target = desktops.getOrNull(index)
                    if (target == null) {
                        (dialog as? AlertDialog)?.listView?.setItemChecked(index, false)
                        if (selected >= 0) (dialog as? AlertDialog)?.listView?.setItemChecked(selected, true)
                        return@setSingleChoiceItems
                    }
                    dialog.dismiss()
                    if (target.id != current.defaultHostId && epoch == accountChange) switchHost(target.id)
                }
                .setNegativeButton("取消", null)
                .show()
        }
    }

    private fun switchHost(hostId: String) = runSessionsJob {
        val epoch = accountChange
        hostStatus.text = "正在切换运行主机…"
        val next = try {
            withHubAccess { sca.selectHost(it, hostId) }
        } catch (_: HostNotFound) {
            showErrorBanner("这台主机尚未登记，列表已刷新")
            refreshHosts()
            return@runSessionsJob
        } catch (_: HostsUnsupported) {
            applyHosts(MingHostState(HostAvailability.UNSUPPORTED))
            showErrorBanner(hostState.summary())
            return@runSessionsJob
        } catch (error: IOException) {
            renderHosts()
            throw error
        }
        if (epoch != accountChange) return@runSessionsJob
        applyHosts(next)
        val chosen = next.defaultHost
        if (chosen?.id == hostId) {
            sendError.visibility = View.GONE
            showRunStatus("已连接 ${next.label(chosen)}")
        } else showErrorBanner("运行主机未按预期更新，请刷新后重试")
    }

    private fun checkUpdate() {
        if (updateJob?.isActive == true) return
        showRunStatus("正在检查 Scallion 更新服务器…")
        updateJob = lifecycleScope.launch {
            val result = updates.check(BuildConfig.VERSION_NAME)
            showRunStatus("")
            val builder = AlertDialog.Builder(this@MainActivity)
                .setTitle(if (result.verified) "铭荼更新 · 已验签" else "铭荼更新")
                .setMessage(result.message)
                .setNegativeButton("关闭", null)
            result.actionUrl?.let { url ->
                builder.setPositiveButton(if (result.verified) "下载并安装" else "查看官网") { _, _ ->
                    if (result.verified) {
                        showRunStatus("正在下载并校验更新…")
                        updateJob = lifecycleScope.launch {
                            try {
                                val apk = updates.download(result, java.io.File(cacheDir, "updates"))
                                val info = packageManager.getPackageArchiveInfo(apk.path, 0)
                                if (info?.packageName != packageName) {
                                    apk.delete()
                                    throw java.io.IOException("安装包不属于铭荼")
                                }
                                val contentUri = androidx.core.content.FileProvider.getUriForFile(
                                    this@MainActivity, "$packageName.updates", apk)
                                startActivity(Intent(Intent.ACTION_VIEW).apply {
                                    setDataAndType(contentUri, "application/vnd.android.package-archive")
                                    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                                })
                            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                                throw cancelled
                            } catch (error: Exception) {
                                showErrorBanner(error.message ?: "无法打开更新安装包")
                            } finally {
                                showRunStatus("")
                            }
                        }
                        return@setPositiveButton
                    }
                    try {
                        startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url.toString())))
                    } catch (_: ActivityNotFoundException) {
                        showErrorBanner("设备上没有可打开下载地址的浏览器")
                    }
                }
            }
            builder.show()
        }
    }

    override fun onDestroy() {
        updateJob?.cancel()
        hostsJob?.cancel()
        client?.close()
        usageJob?.cancel()
        super.onDestroy()
    }
}

internal fun modelPriceSubtitle(model: ScaModel): String = buildList {
    model.billingMode?.let(::add)
    fun price(value: Double, currency: String?): String {
        val number = java.math.BigDecimal.valueOf(value).stripTrailingZeros().toPlainString()
        return when (currency) {
            "CNY" -> "¥$number"
            null -> number
            else -> "$number $currency"
        }
    }
    val unit = listOfNotNull(model.priceBasis, model.billingUnit).distinct().joinToString(" · ")
    val rates = listOfNotNull(
        (model.paygInputPer1m ?: model.inputPrice)?.let {
            val basis = if (unit.isNotEmpty()) "" else if (model.paygInputPer1m != null) " / 每百万 tokens" else "（计费单位未提供）"
            "输入 ${price(it, model.currency)}$basis"
        },
        (model.paygOutputPer1m ?: model.outputPrice)?.let {
            val basis = if (unit.isNotEmpty()) "" else if (model.paygOutputPer1m != null) " / 每百万 tokens" else "（计费单位未提供）"
            "输出 ${price(it, model.currency)}$basis"
        }
    )
    if (rates.isNotEmpty()) add(rates.joinToString(" / "))
    if (model.paygCallPrice != null) add("调用 ${price(model.paygCallPrice, "CNY")} / 次")
    else model.callPrice?.let { add("调用 ${price(it, model.currency)}" + if (unit.isEmpty()) "（计费单位未提供）" else "") }
    if (unit.isNotEmpty()) add(unit)
    model.billingHint?.let(::add)
    model.requiresTier?.let { add("需 $it") }
    if (!model.available) add("暂不可用")
}.joinToString(" · ")
