package systems.ming.assistant

import android.app.ActivityManager
import android.animation.ValueAnimator
import android.content.ActivityNotFoundException
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.graphics.drawable.Animatable
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.pdf.PdfRenderer
import android.net.Uri
import android.os.Build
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
import android.widget.PopupMenu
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
import androidx.appcompat.app.AppCompatDialog
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.doOnNextLayout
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
        private const val HISTORY_PAGE_SIZE = 120
        private const val MAIN_SESSION_ID = "main"
        private const val MAIN_SESSION_TITLE = "与铭荼的对话"
    }

    private data class BubbleRow(
        val container: LinearLayout,
        val senderView: TextView,
        val bodyView: TextView,
        val sender: String,
        val files: List<MingFile>,
        var sequence: Long
    )

    private lateinit var titleView: TextView
    private lateinit var status: TextView
    private lateinit var hostStatus: TextView
    private lateinit var runStatus: TextView
    private lateinit var petDock: View
    private lateinit var petDockImage: ImageView
    private lateinit var workspaceOpen: Button
    private lateinit var sendError: TextView
    private lateinit var transcript: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var welcome: ScrollView
    private lateinit var welcomeLogin: Button
    private var scrollScheduled = false
    private lateinit var message: EditText
    private lateinit var stop: Button
    private lateinit var sessions: Button
    private lateinit var send: Button
    private lateinit var attach: Button
    private lateinit var attachmentDraft: TextView
    private lateinit var outboxStatus: TextView
    private lateinit var login: Button
    private lateinit var newSession: Button
    private lateinit var settingsToggle: Button
    private lateinit var mainSessionBtn: Button
    private lateinit var navigationDialog: AppCompatDialog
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
    private var receiptJob: Job? = null
    private var currentPetStatus = "可以开始"
    private var petArtworkKey: String? = null
    private var petAnimation: Animatable? = null
    private var client: MingChatClient? = null
    private var localMode = false
    private var largeFont = false
    private var keyboardVisible = false
    private val rows = mutableMapOf<String, BubbleRow>()
    private val earlierMessages = linkedMapOf<String, MingMessage>()
    private lateinit var loadEarlier: Button
    private var newHistoryCount = 0
    private val files by lazy { MingFiles(contentResolver) }
    private val thumbnailSlots = Semaphore(2)
    private val selectedFiles = mutableListOf<PickedMingFile>()
    private val restoredFiles = mutableListOf<MingFile>()
    private var fileJob: Job? = null
    private var pickerClient: MingChatClient? = null
    private data class FileSelection(val session: String, val account: Int, val file: MingFile, val gallery: List<MingFile> = listOf(file))
    private var savingFile: FileSelection? = null
    private lateinit var nestedCorners: NestedCorners
    private var filePreviewDialog: AlertDialog? = null
    private val selectFiles = registerForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        val target = pickerClient
        pickerClient = null
        if (target == null || client !== target || uris.isEmpty()) return@registerForActivityResult
        if (uris.size + selectedFiles.size + restoredFiles.size > 5) {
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
            val followOutput = ::scroll.isInitialized && nearTranscriptBottom()
            view.updatePadding(padding + safe.left, padding + safe.top, padding + safe.right, padding + safe.bottom)
            val typing = insets.isVisible(WindowInsetsCompat.Type.ime())
            if (typing != keyboardVisible && ::send.isInitialized) {
                keyboardVisible = typing
                petDock.visibility = if (typing) View.GONE else View.VISIBLE
                if (typing) petAnimation?.stop() else petAnimation?.start()
                updateControls()
                renderHosts()
                if (followOutput) scroll.post { scroll.fullScroll(View.FOCUS_DOWN) }
            }
            insets
        }
        val navigation = layoutInflater.inflate(R.layout.dialog_navigation, null)
        navigationDialog = AppCompatDialog(this).apply {
            supportRequestWindowFeature(android.view.Window.FEATURE_NO_TITLE)
            setContentView(navigation)
            setCanceledOnTouchOutside(true)
        }
        findViewById<View>(R.id.navigationToggle).setOnClickListener { showNavigation() }
        titleView = findViewById(R.id.title)
        status = findViewById(R.id.status)
        status.setOnClickListener {
            if (bearer == null && legacy == null) showNavigation() else showConnectionDetails()
        }
        hostStatus = navigation.findViewById(R.id.hostStatus)
        hostStatus.setOnClickListener {
            navigationDialog.dismiss()
            if (localMode) returnToRemote() else chooseHost()
        }
        runStatus = findViewById(R.id.runStatus)
        petDock = findViewById(R.id.petDock)
        petDockImage = findViewById(R.id.petDockImage)
        petDock.setOnClickListener { showPetStatusDialog() }
        workspaceOpen = navigation.findViewById(R.id.workspaceOpen)
        workspaceOpen.setOnClickListener {
            navigationDialog.dismiss()
            showWorkspaceDialog()
        }
        sendError = findViewById(R.id.sendError)
        transcript = findViewById(R.id.transcript)
        loadEarlier = findViewById(R.id.earlierMessages)
        loadEarlier.setOnClickListener { displayHistoryPage(keepPosition = true) }
        scroll = findViewById(R.id.transcriptScroll)
        message = findViewById(R.id.message)
        welcome = findViewById(R.id.welcome)
        welcomeLogin = findViewById(R.id.welcomeLogin)
        welcomeLogin.setOnClickListener { login.performClick() }
        findViewById<Button>(R.id.welcomePlan).setOnClickListener { fillPrompt("帮我按优先级整理本周的待办事项。") }
        findViewById<Button>(R.id.welcomeIdea).setOnClickListener { fillPrompt("给我一些适合本周尝试的小点子。") }
        stop = findViewById(R.id.stop)
        sessions = navigation.findViewById(R.id.sessions)
        send = findViewById(R.id.send)
        login = navigation.findViewById(R.id.login)
        newSession = navigation.findViewById(R.id.newSession)
        settingsToggle = navigation.findViewById(R.id.settingsToggle)
        mainSessionBtn = navigation.findViewById(R.id.mainSessionBtn)
        accountPanel = navigation.findViewById(R.id.accountPanel)
        accountSummary = navigation.findViewById(R.id.accountSummary)
        usageProgress = navigation.findViewById(R.id.usageProgress)
        usageCaption = navigation.findViewById(R.id.usageCaption)
        refreshUsage = navigation.findViewById(R.id.refreshUsage)
        selectModel = navigation.findViewById(R.id.selectModel)
        attach = findViewById(R.id.attachFile)
        attachmentDraft = findViewById(R.id.attachmentDraft)
        outboxStatus = findViewById(R.id.outboxStatus)
        outboxStatus.setOnClickListener { showOutbox() }
        tokenStore = ScaTokenStore(this)

        largeFont = prefs.getBoolean("large_font", false)
        applyFontSize()
        updatePetStatus("可以开始")
        workspaceOpen.visibility = View.VISIBLE

        accountPanel.background = roundedBox(0xffffffff.toInt(), 0xffe2e5ea.toInt(), 10f)
        nestedCorners.add(accountPanel, dp(10f).toFloat())
        runStatus.background = roundedBox(0xffeef3f0.toInt(), 0xffcdded5.toInt(), 8f)
        sendError.background = roundedBox(0xfffdf2f1.toInt(), 0xffefd0cd.toInt(), 8f)

        login.setOnClickListener {
            navigationDialog.dismiss()
            if (bearer == null) startDeviceLogin() else retryWorkspace()
        }
        settingsToggle.setOnClickListener {
            navigationDialog.dismiss()
            showSettingsDialog()
        }
        navigation.findViewById<View>(R.id.localRuntime).setOnClickListener {
            navigationDialog.dismiss()
            litePage.launch(Intent(this, MingLiteActivity::class.java))
        }
        mainSessionBtn.setOnClickListener {
            navigationDialog.dismiss()
            if (localMode) returnToRemote()
            else if (client?.sessionId != MAIN_SESSION_ID) {
                openSession(MingSession(MAIN_SESSION_ID, MAIN_SESSION_TITLE))
            }
        }
        attach.setOnClickListener {
            pickerClient = client
            selectFiles.launch(arrayOf("*/*"))
        }
        attachmentDraft.setOnClickListener {
            AlertDialog.Builder(this).setTitle("移除附件").setItems((restoredFiles.map { it.name } + selectedFiles.map { it.name }).toTypedArray()) { _, index ->
                if (index in restoredFiles.indices) restoredFiles.removeAt(index)
                else if (index - restoredFiles.size in selectedFiles.indices) selectedFiles.removeAt(index - restoredFiles.size)
                renderAttachmentDraft()
            }.show()
        }
        send.setOnClickListener { sendWithAttachments(queued = client?.isRunning == true) }
        send.setOnLongClickListener {
            if (client != null) {
                AlertDialog.Builder(this).setTitle("发送方式")
                    .setItems(arrayOf("本轮结束后发送", "立即提交到主机")) { _, index ->
                        sendWithAttachments(queued = index == 0)
                    }.show()
            }
            true
        }
        stop.setOnClickListener { client?.stop() }
        sessions.setOnClickListener {
            navigationDialog.dismiss()
            selectSession()
        }
        newSession.setOnClickListener {
            navigationDialog.dismiss()
            createSession()
        }
        refreshUsage.setOnClickListener { refreshAccountUsage() }
        selectModel.setOnClickListener {
            navigationDialog.dismiss()
            chooseModel()
        }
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
                } else status.text = "远程模式 · 未登录"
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

    private fun fillPrompt(prompt: String) {
        if (message.text.isBlank()) message.setText(prompt)
        message.setSelection(message.length())
        message.requestFocus()
    }

    private fun updateWelcome() {
        val empty = rows.isEmpty()
        welcome.visibility = if (empty) View.VISIBLE else View.GONE
        scroll.visibility = if (empty) View.GONE else View.VISIBLE
        if (!empty) return
        val needsLogin = !localMode && bearer == null && legacy == null
        welcomeLogin.visibility = if (needsLogin) View.VISIBLE else View.GONE
        welcomeLogin.isEnabled = login.isEnabled
        findViewById<TextView>(R.id.welcomeHint).text = if (needsLogin) {
            "登录后，接着和电脑上的铭荼聊。"
        } else "从一句话开始，交给铭荼一起完成。"
        val prompts = if (needsLogin) View.GONE else View.VISIBLE
        findViewById<View>(R.id.welcomePlan).visibility = prompts
        findViewById<View>(R.id.welcomeIdea).visibility = prompts
    }

    private fun applyFontSize() {
        findViewById<TextView>(R.id.welcomeTitle).textSize = if (largeFont) 27f else 24f
        findViewById<TextView>(R.id.welcomeHint).textSize = if (largeFont) 17f else 15f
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
        sendError.setTextSize(TypedValue.COMPLEX_UNIT_SP, statusSize)
        message.setTextSize(TypedValue.COMPLEX_UNIT_SP, bodySize)
        for (row in rows.values) {
            row.senderView.setTextSize(TypedValue.COMPLEX_UNIT_SP, captionSize)
            row.bodyView.setTextSize(TypedValue.COMPLEX_UNIT_SP, bodySize)
        }
    }

    private fun showNavigation() {
        updateControls()
        renderHosts()
        navigationDialog.show()
        navigationDialog.window?.apply {
            setBackgroundDrawableResource(android.R.color.transparent)
            setGravity(Gravity.START)
            setLayout(minOf(dp(360f), (resources.displayMetrics.widthPixels * .9f).toInt()),
                android.view.ViewGroup.LayoutParams.MATCH_PARENT)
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
            actions.add((if (localMode) "返回远程主对话" else "切换到主对话 (main)") to {
                if (localMode) returnToRemote() else openSession(MingSession(MAIN_SESSION_ID, MAIN_SESSION_TITLE))
            })
            actions.add("模型与思考 · $modelName" to { chooseModel() })
            if (bearer != null) actions.add("刷新主站套餐与用量" to { refreshAccountUsage() })
            actions.add("连接详情与待发送消息" to { showConnectionDetails() })
            if (localMode) actions.add("查看手机本机文件" to { showLocalFiles() })
            if (!localMode) actions.add("选择桌面电脑" to { chooseHost() })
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
            .setView(ScrollView(this).apply { addView(container) })
            .setNegativeButton("关闭", null)
            .create()
        for ((label, action) in actions) {
            container.addView(TextView(this).apply {
                text = label
                gravity = Gravity.CENTER_VERTICAL
                minHeight = dp(48f)
                setPadding(dp(4f), dp(8f), dp(4f), dp(8f))
                setTextColor(0xff365d50.toInt())
                setTextSize(TypedValue.COMPLEX_UNIT_SP, if (largeFont) 18f else 16f)
                isFocusable = true
                val ripple = TypedValue()
                theme.resolveAttribute(android.R.attr.selectableItemBackground, ripple, true)
                setBackgroundResource(ripple.resourceId)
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
        welcomeLogin.isEnabled = false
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
        val action = petActionForStatus(currentPetStatus)
        val animate = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P && ValueAnimator.areAnimatorsEnabled() &&
            !(getSystemService(ACTIVITY_SERVICE) as ActivityManager).isLowRamDevice
        val artworkKey = "$action:$animate"
        if (petArtworkKey != artworkKey) {
            petAnimation?.stop()
            petAnimation = null
            val artwork = when (action) {
                "acknowledged" -> R.raw.ming_pet_acknowledged to R.drawable.ming_pet_acknowledged
                "working" -> R.raw.ming_pet_working to R.drawable.ming_pet_working
                "image" -> R.raw.ming_pet_image to R.drawable.ming_pet_image
                "video" -> R.raw.ming_pet_video to R.drawable.ming_pet_video
                "research" -> R.raw.ming_pet_research to R.drawable.ming_pet_research
                "thinking" -> R.raw.ming_pet_thinking to R.drawable.ming_pet_thinking
                "waiting" -> R.raw.ming_pet_waiting to R.drawable.ming_pet_waiting
                "completed" -> R.raw.ming_pet_completed to R.drawable.ming_pet_completed
                "failed" -> R.raw.ming_pet_failed to R.drawable.ming_pet_failed
                "offline" -> R.raw.ming_pet_offline to R.drawable.ming_pet_offline
                "organize" -> R.raw.ming_pet_organize to R.drawable.ming_pet_organize
                "document" -> R.raw.ming_pet_document to R.drawable.ming_pet_document
                else -> null
            }
            val drawable = if (artwork != null && animate && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                try {
                    ImageDecoder.decodeDrawable(ImageDecoder.createSource(resources, artwork.first))
                } catch (_: IOException) { null }
            } else null
            if (drawable != null) {
                petDockImage.setImageDrawable(drawable)
                petAnimation = drawable as? Animatable
            } else {
                val fallback = if (currentPetPhase == PetPhase.WORKING) R.drawable.ming_pet_working else R.drawable.ming_pet_idle
                petDockImage.setImageResource(artwork?.second ?: fallback)
            }
            petArtworkKey = artworkKey
        }
        if (!keyboardVisible && lifecycle.currentState.isAtLeast(androidx.lifecycle.Lifecycle.State.STARTED)) {
            petAnimation?.start()
        } else petAnimation?.stop()
        petDock.contentDescription = "铭荼状态：$currentPetStatus。打开活动与主机状态"
        petDock.visibility = if (keyboardVisible) View.GONE else View.VISIBLE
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
        workspaceJob = null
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
        list.tag = if (fileId == null) "资讯" else "资源库"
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
            } finally {
                workspaceOpen.isEnabled = bearer != null || legacy != null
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

        val tabs = listOf("资讯", "点子", "目标", "资源库", "操作记录")
        val selected = list.tag as? String ?: tabs.first()
        val bar = LinearLayout(this)
        for (label in tabs) {
            bar.addView(Button(this).apply {
                text = if (label == "操作记录") "记录" else label
                contentDescription = label
                setTextSize(TypedValue.COMPLEX_UNIT_SP, if (largeFont) 16f else 14f)
                isSelected = selected == label
                setTextColor(if (isSelected) 0xff205c50.toInt() else 0xff545c64.toInt())
                background = roundedBox(if (isSelected) 0xffdef2eb.toInt() else 0x00000000, 0, 16f)
                minWidth = dp(48f)
                minimumWidth = dp(48f)
                setPadding(dp(7f), 0, dp(7f), 0)
                setOnClickListener {
                    list.tag = label
                    renderWorkspace(snapshot, statusLine, list, dialog)
                    (list.parent.parent as? ScrollView)?.scrollTo(0, 0)
                }
            })
        }
        list.addView(android.widget.HorizontalScrollView(this).apply {
            isHorizontalScrollBarEnabled = false
            addView(bar)
            doOnNextLayout { bar.getChildAt(tabs.indexOf(selected))?.let { scrollTo(it.left - dp(12f), 0) } }
        })
        if (selected == "资讯") {
            if (snapshot.editions.isEmpty()) addWorkspaceEmpty(list, "还没有资讯")
            for (edition in snapshot.editions) {
                val articles = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
                if (edition.units.isEmpty()) addWorkspaceEmpty(articles, when (edition.status) {
                    "writing" -> "正在编写…"
                    "failed" -> "这一版未能完成"
                    else -> "暂无文章"
                })
                for (unit in edition.units) {
                    fun target() = JSONObject().put("editionId", edition.id).put("unitId", unit.id)
                    val readArticle = {
                        val article = TextView(this).apply {
                            setPadding(dp(20f), dp(14f), dp(20f), dp(20f))
                            setTextSize(TypedValue.COMPLEX_UNIT_SP, if (largeFont) 19f else 16f)
                            setLineSpacing(0f, 1.3f)
                            autoLinkMask = Linkify.WEB_URLS
                            text = buildString {
                                append(unit.content.ifBlank { unit.summary })
                                for (source in unit.sources) append("\n\n").append(source.title).append("\n").append(source.url)
                            }
                            setTextIsSelectable(true)
                        }
                        AlertDialog.Builder(this).setTitle(unit.title).setView(ScrollView(this).apply { addView(article) })
                            .setNegativeButton("关闭", null).setPositiveButton("带入对话") { _, _ ->
                                dialog.dismiss()
                                if (message.text.isNotBlank()) message.append("\n")
                                message.append("聊聊《${unit.title}》\n${unit.summary}")
                                message.requestFocus()
                            }.show()
                        if (!unit.read) sendWorkspaceAction("feed.read", target(), dialog, statusLine, list)
                    }
                    val saveArticle = {
                        sendWorkspaceAction("feed.react", target().put("saved", !unit.saved), dialog, statusLine, list)
                    }
                    addWorkspaceCard(articles, unit.title, unit.summary, listOf(
                        (if (unit.read) "再读" else "阅读全文") to readArticle,
                        (if (unit.saved) "取消收藏" else "收藏") to saveArticle))
                }
                addWorkspaceSection(list, listOf(edition.title, edition.date).filter(String::isNotBlank).joinToString(" · "), articles)
            }
        } else if (selected == "点子") {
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
        } else if (selected == "目标") {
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
        } else if (selected == "资源库") {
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
        } else {
            val actionItems = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
            if (snapshot.actions.isEmpty()) addWorkspaceEmpty(actionItems, "暂无待处理操作")
            snapshot.actions.forEach { action ->
                val details = listOf(action.status, action.error).filter(String::isNotBlank).joinToString(" · ")
                addWorkspaceCard(actionItems, action.action, details)
            }
            addWorkspaceSection(list, "操作记录", actionItems)
        }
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
            setPadding(dp(13f), dp(13f), dp(13f), dp(12f))
            background = roundedBox(0xffffffff.toInt(), 0xffe2e5ea.toInt(), 16f)
            nestedCorners.add(this, dp(16f).toFloat())
            val margin = dp(10f)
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
                orientation = if (largeFont || actions.size > 2 || actions.any { it.first.length > 6 })
                    LinearLayout.VERTICAL else LinearLayout.HORIZONTAL
                gravity = Gravity.END
            }
            controls.setPadding(0, dp(10f), 0, 0)
            actions.forEachIndexed { index, (label, action) ->
                controls.addView(Button(this).apply {
                    layoutParams = LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
                    ).apply {
                        if (index > 0 && controls.orientation == LinearLayout.HORIZONTAL) marginStart = dp(8f)
                        if (index > 0 && controls.orientation == LinearLayout.VERTICAL) topMargin = dp(6f)
                    }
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
        if (localMode && client?.isRunning == true) {
            showErrorBanner("请先停止本机任务，再切换到远程对话。")
            return
        }
        localMode = false
        attach.contentDescription = "添加附件"
        clearTranscript()
        val displayTitle = if (session.id == MAIN_SESSION_ID) "${session.title} (main)" else session.title
        sessions.text = "切换会话 · $displayTitle"
        titleView.text = if (session.id == MAIN_SESSION_ID) "铭荼 · 主对话" else "铭荼 · ${session.title}"
        val account = workspace
        val userKey = account?.userId
        prefs.edit().putString(if (userKey == null) "session_id" else "session_$userKey", session.id).apply()
        currentModelId = savedModel(modelPreferenceKey(userKey, session.id))
        val identity = account?.let { "${it.access.hub}|${it.userId}" }
            ?: legacy?.let { "${it.hub}|${it.token}" } ?: return
        val outbox = try { MingOutboxStore(this, identity, session.id).open() }
        catch (_: Exception) {
            showErrorBanner("无法读取待发送记录，请保留应用数据并重试")
            return
        }
        client = MingImClient(session.id, ::getAccess, ::invalidateTicket, outbox, object : MingImClient.Listener {
            override fun onState(state: String) {
                finishHistory()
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
                finishHistory()
                status.text = message
                showErrorBanner(message)
            }
            override fun onMessage(message: MingMessage) {
                if (message.replay && message.seq > 0 && !rows.containsKey(message.id)) {
                    // Merge repeated deltas by id before allocating bubbles and loading thumbnails.
                    if (earlierMessages.put(message.id, message) == null) newHistoryCount++
                    return
                }
                if (!message.replay) finishHistory()
                showMessage(message)
            }
            override fun onHosts(value: JSONObject) { applyHosts(MingHostState.parse(value)) }
            override fun onPresence() { if (hostState.availability != HostAvailability.UNSUPPORTED) refreshHosts() }
            override fun onLoginExpired() { clearAccount("SCA 登录已过期，请重新授权") }
            override fun onOutbox(items: List<PendingMessage>) { renderOutbox(items) }
            override fun onRunState(runId: String?, running: Boolean, label: String) {
                send.text = if (running) "排队" else "发送"
                send.contentDescription = if (running) "本轮结束后发送，长按选择发送方式" else "发送消息，长按选择发送方式"
                stop.isEnabled = running
                stop.visibility = if (running) View.VISIBLE else View.GONE
                showRunStatus(label)
            }
        })
        updateControls()
        renderHosts()
        client?.updateHost(hostState)
        client?.connect()
        if (session.id == MAIN_SESSION_ID) refreshHosts()
    }

    private val litePage = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        if (result.resultCode == RESULT_OK) openLocalSession()
    }

    private fun openLocalSession() {
        val account = workspace
        if (bearer == null || account == null) {
            showErrorBanner("请先登录 SCA，本机模型请求使用当前主站账户。")
            return
        }
        if (client?.isRunning == true) {
            showErrorBanner("请先等待当前任务完成或停止生成，再切换执行位置。")
            return
        }
        clearTranscript()
        localMode = true
        titleView.text = "铭荼 · 手机本机"
        sessions.text = "返回远程主对话"
        currentModelId = savedModel(modelPreferenceKey(account.userId, "lite-main"))
        client = MingLiteClient(this, "${account.access.hub}|${account.userId}", { bearer }, object : MingImClient.Listener {
            override fun onState(state: String) { status.text = state; updatePetStatus(state) }
            override fun onMessage(message: MingMessage) { showMessage(message) }
            override fun onError(message: String) { showErrorBanner(message) }
            override fun onLoginExpired() { clearAccount("SCA 登录已过期，请重新授权") }
            override fun onRunState(runId: String?, running: Boolean, label: String) {
                stop.visibility = if (running) View.VISIBLE else View.GONE
                stop.isEnabled = running
                send.text = "发送"
                showRunStatus(label)
            }
        }, { path, size, decide ->
            var answered = false
            AlertDialog.Builder(this).setTitle("允许保存本机文件？")
                .setMessage("工作区文件 $path\n写入 $size 字节")
                .setPositiveButton("允许") { _, _ -> answered = true; decide(true) }
                .setNegativeButton("拒绝") { _, _ -> answered = true; decide(false) }
                .setOnDismissListener { if (!answered) decide(false) }.show()
        })
        client?.connect()
        updateControls()
        renderHosts()
    }

    private fun returnToRemote() {
        if (client?.isRunning == true) {
            showErrorBanner("请先停止本机任务，再返回远程主机。")
            return
        }
        openSession(MingSession(MAIN_SESSION_ID, MAIN_SESSION_TITLE))
    }

    private fun showLocalFiles() {
        val account = workspace ?: return
        val epoch = accountChange
        val key = java.security.MessageDigest.getInstance("SHA-256")
            .digest("${account.access.hub}|${account.userId}".toByteArray()).joinToString("") { "%02x".format(it) }
        val directory = File(noBackupFilesDir, "ming-os-lite/accounts/$key/workspace")
        lifecycleScope.launch {
            try {
                val entries = withContext(Dispatchers.IO) {
                    directory.listFiles().orEmpty().filter { file ->
                        MingFile.safeName(file.name) && file.isFile && file.length() in 1..(50L * 1024 * 1024) &&
                            file.canonicalFile.parentFile == directory.canonicalFile
                    }.sortedBy { it.name }.take(1000)
                }
                if (epoch != accountChange || !localMode) return@launch
                if (entries.isEmpty()) {
                    Toast.makeText(this@MainActivity, "本机工作区还没有文件，可让铭荼保存一份笔记。", Toast.LENGTH_LONG).show()
                    return@launch
                }
                AlertDialog.Builder(this@MainActivity).setTitle("手机本机文件")
                    .setItems(entries.map { "${it.name} · ${it.length()} 字节" }.toTypedArray()) { _, index ->
                        lifecycleScope.launch {
                            try {
                                val entry = entries[index]
                                val target = withContext(Dispatchers.IO) {
                                    check(entry.canonicalFile.parentFile == directory.canonicalFile)
                                    check(entry.isFile && entry.length() in 1..(50L * 1024 * 1024))
                                    val shared = File(cacheDir, "shared-files/${UUID.randomUUID()}").apply { mkdirs() }
                                    entry.copyTo(File(shared, entry.name))
                                }
                                if (epoch != accountChange || !localMode) {
                                    target.delete()
                                    return@launch
                                }
                                val uri = FileProvider.getUriForFile(this@MainActivity, "$packageName.updates", target)
                                val mime = android.webkit.MimeTypeMap.getSingleton()
                                    .getMimeTypeFromExtension(target.extension.lowercase()) ?: "application/octet-stream"
                                startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType(mime)
                                    .putExtra(Intent.EXTRA_STREAM, uri).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION),
                                    "打开或另存 ${target.name}"))
                            } catch (error: Exception) { showErrorBanner(error.message ?: "本机文件暂不可用") }
                        }
                    }.setNegativeButton("关闭", null).show()
            } catch (_: Exception) { showErrorBanner("无法读取本机工作区") }
        }
    }

    private fun clearTranscript() {
        fileJob?.cancel()
        fileJob = null
        pickerClient = null
        selectedFiles.clear()
        restoredFiles.clear()
        renderAttachmentDraft()
        client?.close()
        client = null
        earlierMessages.clear()
        newHistoryCount = 0
        loadEarlier.visibility = View.GONE
        rows.clear()
        renderOutbox(emptyList())
        send.text = "发送"
        transcript.removeAllViews()
        updateWelcome()
        message.text.clear()
        stop.isEnabled = false
        stop.visibility = View.GONE
        showRunStatus("")
        sendError.visibility = View.GONE
        updatePetStatus("已断开")
        sessions.text = "切换会话"
    }

    private fun showRunStatus(label: String) {
        receiptJob?.cancel()
        receiptJob = null
        if (petPhaseForStatus(label) == PetPhase.ACKNOWLEDGED) {
            receiptJob = lifecycleScope.launch {
                delay(1800)
                receiptJob = null
                if (runStatus.text == label && currentPetStatus == label) showRunStatus("正在思考")
            }
        }
        runStatus.text = label
        runStatus.visibility = if (label.isBlank() || outboxStatus.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        if (sendError.visibility != View.VISIBLE) {
            updatePetStatus(label.ifBlank { if (client == null) "已断开" else status.text.toString() })
        }
    }

    private fun clearAccount(label: String) = runAccountJob { resetAccount(label) }

    private suspend fun resetAccount(label: String) {
        val pendingCleared = try {
            client?.clearPending()
            true
        } catch (_: IOException) { false }
        accountChange++
        filePreviewDialog?.dismiss()
        sessionsJob?.cancel()
        usageJob?.cancel()
        usageJob = null
        currentUsage = null
        hostsJob?.cancel()
        localMode = false
        hostState = MingHostState()
        renderHosts()
        modelCatalog = listOf(ScaModel("auto", "Auto", true))
        currentModelId = "auto"
        bearer = null
        workspace = null
        legacy = null
        clearTranscript()
        titleView.text = "铭荼 · 主对话"
        accountSummary.text = "登录后查看主站账户、套餐与用量"
        usageProgress.visibility = View.GONE
        usageCaption.visibility = View.GONE
        updateControls()
        prefs.edit().remove("access_token").remove("hub_url").apply()
        withContext(Dispatchers.IO + NonCancellable) { tokenStore.clear() }
        status.text = if (pendingCleared) label else "$label · 待发送记录未清除，请重新登录后核对"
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
                modelCatalog = listOf(ScaModel("auto", if (usage.mode == "free") "Free（默认）" else "Auto", true)) + models.filter { it.id != "auto" }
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

    private fun savedModel(key: String): String {
        val model = prefs.getString(key, "auto") ?: "auto"
        // Before per-role settings, Free was the automatic route for a free account.
        return if (model == "free" && !prefs.contains("${key}_main_effort")) "auto" else model
    }

    private fun currentPolicyKey() = modelPreferenceKey(workspace?.userId, client?.sessionId ?: MAIN_SESSION_ID)

    private fun modelPolicy(): JSONObject {
        val key = currentPolicyKey()
        return JSONObject().apply {
            for (role in listOf("main", "child", "grandchild")) {
                val model = if (role == "main") currentModelId else prefs.getString("${key}_${role}", "auto")
                put(role, JSONObject().put("model", model).put("effort", prefs.getString("${key}_${role}_effort", "auto")))
            }
        }
    }

    private fun chooseModel() {
        val key = currentPolicyKey()
        val policy = modelPolicy()
        val levels = listOf("main" to "主模型", "child" to "子代理", "grandchild" to "孙代理")
        val efforts = linkedMapOf("auto" to "Auto", "low" to "低", "medium" to "中", "high" to "高")
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20f), dp(8f), dp(20f), dp(4f))
        }
        content.addView(TextView(this).apply {
            text = if (currentUsage?.mode == "free") "默认使用 Free 模型集。手动选择的按量模型单独计费。"
                else if (localMode) "本机模式仅使用主模型，按任务难度自动选择。"
                else "日常任务优先使用可用的 DeepSeek。子代理和孙代理由各自的上级分派，手动选择优先。"
        })
        for ((role, title) in levels.take(if (localMode) 1 else 3)) {
            val row = policy.getJSONObject(role)
            content.addView(TextView(this).apply {
                text = title
                setPadding(0, dp(16f), 0, dp(4f))
                setTypeface(typeface, android.graphics.Typeface.BOLD)
            })
            val controls = LinearLayout(this)
            val modelButton = Button(this).apply { isAllCaps = false }
            val effortButton = Button(this).apply { isAllCaps = false }
            fun refresh() {
                val id = row.getString("model")
                modelButton.text = modelCatalog.firstOrNull { it.id == id }?.name ?: id
                effortButton.text = "思考 · ${efforts[row.getString("effort")]}"
            }
            refresh()
            modelButton.setOnClickListener {
                pickModel(title, row.getString("model")) { row.put("model", it); refresh() }
            }
            effortButton.setOnClickListener {
                AlertDialog.Builder(this).setTitle("$title · 思考强度")
                    .setSingleChoiceItems(efforts.values.toTypedArray(), efforts.keys.indexOf(row.getString("effort"))) { dialog, index ->
                        row.put("effort", efforts.keys.elementAt(index))
                        refresh()
                        dialog.dismiss()
                    }.show()
            }
            controls.addView(modelButton, LinearLayout.LayoutParams(0, -2, 1.4f))
            controls.addView(effortButton, LinearLayout.LayoutParams(0, -2, 1f).apply {
                marginStart = dp(8f)
            })
            content.addView(controls)
        }
        fun save(reset: Boolean) {
            if (key != currentPolicyKey()) return
            val editor = prefs.edit()
            for ((role, _) in levels) {
                val row = policy.getJSONObject(role)
                val id = if (reset) "auto" else row.getString("model")
                if (role == "main") currentModelId = id
                editor.putString(if (role == "main") key else "${key}_${role}", id)
                editor.putString("${key}_${role}_effort", if (reset) "auto" else row.getString("effort"))
            }
            editor.apply()
            updateModelButton()
        }
        val dialog = AlertDialog.Builder(this).setTitle("模型与思考")
            .setView(ScrollView(this).apply { addView(content) })
            .setNeutralButton("恢复 Auto") { _, _ -> save(true) }
            .setNegativeButton("取消", null)
            .setPositiveButton("保存") { _, _ -> save(false) }.show()
        val background = TypedValue()
        if (dialog.context.theme.resolveAttribute(android.R.attr.colorBackground, background, true)) {
            dialog.window?.setBackgroundDrawable(roundedBox(background.data, 0, 20f))
        }
    }

    private fun pickModel(title: String, current: String, select: (String) -> Unit) {
        val selectedIndex = modelCatalog.indexOfFirst { it.id == current }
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
            .setTitle("$title · 选择模型")
            .setSingleChoiceItems(adapter, selectedIndex) { dialog, index ->
                val model = modelCatalog[index]
                if (!model.available) return@setSingleChoiceItems
                select(model.id)
                dialog.dismiss()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun modelPreferenceKey(userId: String?, sessionId: String) =
        if (userId.isNullOrBlank()) "model_default_$sessionId" else "model_${userId}_$sessionId"

    private fun updateModelButton() {
        val model = modelCatalog.firstOrNull { it.id == currentModelId }
        selectModel.text = "模型与思考 · ${model?.name ?: "Auto"}"
        val loggedIn = bearer != null || legacy != null
        selectModel.visibility = if (loggedIn) View.VISIBLE else View.GONE
        selectModel.isEnabled = loggedIn && modelCatalog.any { it.available }
        mainSessionBtn.visibility = if (loggedIn && client?.sessionId != MAIN_SESSION_ID) View.VISIBLE else View.GONE
        mainSessionBtn.isEnabled = loggedIn && client?.sessionId != MAIN_SESSION_ID
    }

    private fun money(value: Double): String = NumberFormat.getCurrencyInstance(Locale.CHINA).format(value)

    private fun count(value: Double): String = if (value % 1.0 == 0.0) {
        value.toLong().toString()
    } else {
        String.format(Locale.CHINA, "%.1f", value)
    }

    private fun updateControls() {
        updateWelcome()
        val authorized = workspace != null || legacy != null || bearer != null
        login.visibility = if (bearer == null && legacy == null) View.VISIBLE else View.GONE
        login.text = "登录 SCA"
        accountPanel.visibility = if (bearer != null || legacy != null) View.VISIBLE else View.GONE
        refreshUsage.visibility = if (bearer != null) View.VISIBLE else View.GONE
        refreshUsage.isEnabled = bearer != null && usageJob?.isActive != true
        workspaceOpen.visibility = if (authorized && !localMode) View.VISIBLE else View.GONE
        workspaceOpen.isEnabled = authorized && workspaceJob?.isActive != true
        updateModelButton()
        send.isEnabled = client != null && fileJob?.isActive != true
        send.alpha = if (send.isEnabled) 1f else .52f
        attach.isEnabled = send.isEnabled && legacy == null && !localMode
        attach.contentDescription = if (localMode) "本机附件尚未接通，请使用远程模式上传" else "添加附件"
        sessions.isEnabled = authorized && !localMode
        newSession.isEnabled = authorized && !localMode
    }

    private fun renderAttachmentDraft() {
        attachmentDraft.text = (restoredFiles.map { it.name } + selectedFiles.map { it.name }).joinToString(" · ")
        attachmentDraft.visibility = if (selectedFiles.isEmpty() && restoredFiles.isEmpty()) View.GONE else View.VISIBLE
    }

    private fun sendWithAttachments(queued: Boolean = false) {
        val transport = client ?: return
        val selected = selectedFiles.toList()
        val restored = restoredFiles.toList()
        val raw = message.text.toString()
        if (raw.isBlank() && selected.isEmpty() && restored.isEmpty()) return
        val selection = modelPolicy()
        if (currentUsage?.mode == "free") {
            for (role in listOf("main", "child", "grandchild")) {
                val row = selection.getJSONObject(role)
                if (row.getString("model") == "auto") row.put("model", "free")
            }
        }
        val model = selection.getJSONObject("main").getString("model")
        val policy = selection.toString()
        val host = hostState.defaultHostId.takeIf { transport.sessionId == MAIN_SESSION_ID }
        send.isEnabled = false
        attach.isEnabled = false
        val job = lifecycleScope.launch(start = CoroutineStart.LAZY) {
            try {
                if (selected.isNotEmpty()) showRunStatus("正在上传附件…")
                val uploaded = restored + selected.map { file ->
                    withHubAccess { files.upload(it, transport.sessionId, host, file, cacheDir) }
                }
                if (client !== transport) return@launch
                val text = raw.ifBlank { "请查看这些附件。" }
                val id = transport.sendText(text, model, uploaded, queued, policy)
                if (id != null) {
                    if (!localMode && !queued) showRunStatus(when {
                        status.text == MingImClient.WAITING -> "已保存，等待运行主机"
                        else -> "已发送，等待主机接收"
                    })
                    sendError.visibility = View.GONE
                    if (message.text.toString() == raw) message.text.clear()
                    selectedFiles.removeAll(selected.toSet())
                    restoredFiles.removeAll(restored.toSet())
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
                    previewFile(entry, target, selection.account, selection)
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

    private suspend fun previewFile(entry: MingFile, cached: File, account: Int, selection: FileSelection) {
        fun show(builder: AlertDialog.Builder) {
            if (account != accountChange || isFinishing) return
            filePreviewDialog?.dismiss()
            filePreviewDialog = builder.show()
        }
        if (entry.mimeType.startsWith("image/")) {
            val bitmap = withContext(Dispatchers.IO) { decodePreview(cached) }
            val image = MingImageView(this).apply {
                contentDescription = "${entry.name}，双指缩放，双击放大或还原"
                setImageBitmap(bitmap)
            }
            val gallery = selection.gallery
            val index = gallery.indexOfFirst { it.id == entry.id }
            val builder = AlertDialog.Builder(this).setTitle(entry.name).setView(image)
                .setPositiveButton("关闭", null)
            if (gallery.size > 1 && index >= 0) {
                builder.setTitle("${entry.name} · ${index + 1} / ${gallery.size}")
                    .setNegativeButton("上一张", null).setNeutralButton("下一张", null)
            }
            show(builder)
            val dialog = filePreviewDialog ?: return
            if (gallery.size > 1 && index >= 0) {
                fun navigate(next: Int) {
                    val file = gallery.getOrNull(next) ?: return
                    dialog.dismiss()
                    useFile(selection.copy(file = file))
                }
                dialog.getButton(AlertDialog.BUTTON_NEGATIVE).apply {
                    isEnabled = index > 0
                    setOnClickListener { navigate(index - 1) }
                }
                dialog.getButton(AlertDialog.BUTTON_NEUTRAL).apply {
                    isEnabled = index < gallery.lastIndex
                    setOnClickListener { navigate(index + 1) }
                }
                image.onSwipe = { direction -> navigate(index + direction) }
            }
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

    private fun fileCard(sessionId: String, file: MingFile, showLibrary: Boolean = true, gallery: List<MingFile> = listOf(file)): View = LinearLayout(this).apply {
        tag = file.id
        orientation = LinearLayout.VERTICAL
        background = roundedBox(0xffffffff.toInt(), 0xffe2e5ea.toInt(), 12f)
        nestedCorners.add(this, dp(12f).toFloat())
        setPadding(dp(10f), dp(5f), dp(10f), dp(5f))
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = dp(6f) }
        val selection = FileSelection(sessionId, accountChange, file, gallery)
        isClickable = true
        isFocusable = true
        contentDescription = "打开附件 ${file.name}"
        setOnClickListener { useFile(selection) }
        val header = LinearLayout(context).apply {
            gravity = Gravity.CENTER_VERTICAL
            orientation = LinearLayout.HORIZONTAL
        }
        header.addView(TextView(context).apply {
            text = "${file.name}\n${String.format(Locale.CHINA, "%.1f", file.size / 1024.0)} KB"
            setTextColor(0xff46504c.toInt())
            setTextSize(TypedValue.COMPLEX_UNIT_SP, if (largeFont) 16f else 14f)
            maxLines = 3
            ellipsize = android.text.TextUtils.TruncateAt.END
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        })
        header.addView(Button(context).apply {
            text = "⋯"
            contentDescription = "${file.name} 的更多操作"
            minWidth = dp(44f)
            setPadding(0, 0, 0, 0)
            background = null
            layoutParams = LinearLayout.LayoutParams(dp(44f), dp(44f))
            setOnClickListener { anchor ->
                PopupMenu(context, anchor).apply {
                    menu.add("打开附件").setOnMenuItemClickListener { useFile(selection); true }
                    menu.add("下载").setOnMenuItemClickListener {
                        savingFile = selection
                        saveFile.launch(file.name)
                        true
                    }
                    if (showLibrary) menu.add("在资源库查看").setOnMenuItemClickListener {
                        showWorkspaceDialog(file.id)
                        true
                    }
                    show()
                }
            }
        })
        addView(header, LinearLayout.LayoutParams(dp(210f), LinearLayout.LayoutParams.WRAP_CONTENT))
        if (file.mimeType.startsWith("image/") && file.size <= 5 * 1024 * 1024) {
            val thumbnail = ImageView(context).apply {
                layoutParams = LinearLayout.LayoutParams(dp(210f), dp(120f))
                scaleType = ImageView.ScaleType.FIT_CENTER
                background = roundedBox(0xfff5f6f8.toInt(), 0xfff5f6f8.toInt(), 8f)
                clipToOutline = true
                visibility = View.GONE
                contentDescription = "预览 ${file.name}"
                setOnClickListener { useFile(selection) }
            }
            addView(thumbnail)
            post { loadThumbnail(thumbnail, selection) }
        }
    }

    private fun finishHistory() {
        if (newHistoryCount == 0) return
        displayHistoryPage(keepPosition = false, limit = minOf(newHistoryCount, HISTORY_PAGE_SIZE))
        newHistoryCount = 0
    }

    private fun displayHistoryPage(keepPosition: Boolean, limit: Int = HISTORY_PAGE_SIZE) {
        val anchor = if (keepPosition) transcript.getChildAt(0) else null
        val offset = (anchor?.top ?: 0) + transcript.top - scroll.scrollY
        val batch = earlierMessages.keys.toList().takeLast(limit)
        for (id in batch) {
            val item = earlierMessages.remove(id) ?: continue
            showMessage(item, keepPosition)
        }
        loadEarlier.visibility = if (earlierMessages.isEmpty()) View.GONE else View.VISIBLE
        if (anchor != null) {
            scroll.doOnNextLayout {
                if (anchor.parent === transcript) scroll.scrollTo(0, anchor.top + transcript.top - offset)
            }
        }
    }

    private fun showMessage(message: MingMessage, keepPosition: Boolean = false) {
        val followOutput = !keepPosition && nearTranscriptBottom()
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
                layoutParams = LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
                )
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
            message.files.forEach { file ->
                wrapper.addView(fileCard(client?.sessionId ?: MAIN_SESSION_ID, file,
                    gallery = message.files.filter { it.mimeType.startsWith("image/") }))
            }
            val sequence = message.seq.takeIf { it > 0 } ?: Long.MAX_VALUE
            val index = rows.values.count { it.sequence <= sequence }
            transcript.addView(wrapper, index)
            BubbleRow(wrapper, meta, bubble, message.sender, message.files, sequence).also { rows[message.id] = it }
        }
        if (row.sequence == Long.MAX_VALUE && message.seq > 0) {
            row.sequence = message.seq
            transcript.removeView(row.container)
            val index = rows.values.count { it !== row && it.sequence <= row.sequence }
            transcript.addView(row.container, index)
        }
        if (welcome.visibility == View.VISIBLE) updateWelcome()
        val delivery = client?.pendingMessages?.firstOrNull { it.id == message.id }
        row.senderView.text = if (delivery == null) senderLabel else "$senderLabel · ${delivery.state.label}"
        row.senderView.setOnClickListener { delivery?.let { showPendingActions(it.id) } }
        if (row.bodyView.text != message.text) {
            row.bodyView.text = message.text
            row.bodyView.contentDescription = "$senderLabel：${message.text}"
        }
        row.bodyView.visibility = if (message.text.isBlank()) View.GONE else View.VISIBLE
        if (existingRow == null && !message.replay && ValueAnimator.areAnimatorsEnabled()) {
            row.container.alpha = 0f
            row.container.translationY = dp(6f).toFloat()
            row.container.translationX = dp(if (isUser) 9f else -6f).toFloat()
            row.container.animate().alpha(1f).translationY(0f).translationX(0f)
                .setInterpolator(android.view.animation.DecelerateInterpolator()).setDuration(220L).start()
        }
        // Respect the system "remove animations" setting.
        scroll.isSmoothScrollingEnabled = ValueAnimator.areAnimatorsEnabled()
        if ((existingRow == null && isUser && message.seq == 0L) || followOutput) {
            if (!scrollScheduled) {
                scrollScheduled = true
                scroll.post {
                    scrollScheduled = false
                    scroll.fullScroll(ScrollView.FOCUS_DOWN)
                }
            }
        }
    }

    private fun nearTranscriptBottom(): Boolean {
        val child = scroll.getChildAt(0) ?: return true
        return child.bottom - (scroll.scrollY + scroll.height - scroll.paddingBottom) <= dp(96f)
    }

    private fun renderOutbox(items: List<PendingMessage>) {
        outboxStatus.visibility = if (items.isEmpty()) View.GONE else View.VISIBLE
        runStatus.visibility = if (items.isEmpty() && runStatus.text.isNotBlank()) View.VISIBLE else View.GONE
        val queued = items.count { it.state == DeliveryState.QUEUED }
        val failed = items.count { it.state == DeliveryState.FAILED }
        outboxStatus.text = buildList {
            if (queued > 0) add("$queued 条排队")
            if (failed > 0) add("$failed 条需处理")
            val waiting = items.size - queued - failed
            if (waiting > 0) add("$waiting 条待确认")
        }.joinToString(" · ") + "  查看 ›"
        rows.forEach { (id, row) ->
            if (row.sender == "user") {
                val entry = items.firstOrNull { it.id == id }
                row.senderView.text = if (entry == null) "我" else "我 · ${entry.state.label}"
                row.senderView.setOnClickListener { if (entry != null) showPendingActions(id) }
            }
        }
    }

    private fun showOutbox() {
        val entries = client?.pendingMessages.orEmpty()
        if (entries.isEmpty()) return
        AlertDialog.Builder(this).setTitle("待发送与待确认")
            .setItems(entries.map { "${it.state.label}\n${it.text.take(60)}" }.toTypedArray()) { _, index ->
                entries.getOrNull(index)?.let { showPendingActions(it.id) }
            }.setNegativeButton("关闭", null).show()
    }

    private fun showPendingActions(id: String) {
        val target = client ?: return
        val entry = target.pendingMessages.firstOrNull { it.id == id } ?: return
        val options = if (entry.state == DeliveryState.SENT || entry.state == DeliveryState.ACCEPTED) arrayOf("核对发送结果")
            else arrayOf(if (entry.state == DeliveryState.QUEUED) "立即提交到主机" else "重试原消息", "撤回并编辑")
        AlertDialog.Builder(this).setTitle(entry.state.label)
            .setItems(options) { _, index ->
                if (client !== target) return@setItems
                try {
                    if (index == 0) target.retry(id, sendNow = true)
                    else {
                        if (message.text.isNotBlank() || selectedFiles.isNotEmpty() || restoredFiles.isNotEmpty()) {
                            showErrorBanner("请先发送或清空输入框，再撤回消息")
                            return@setItems
                        }
                        val withdrawn = target.withdraw(id) ?: return@setItems
                        rows.remove(id)?.let { transcript.removeView(it.container) }
                        updateWelcome()
                        message.setText(withdrawn.text)
                        message.setSelection(message.length())
                        restoredFiles.addAll(withdrawn.files)
                        renderAttachmentDraft()
                    }
                } catch (error: Exception) { showErrorBanner(error.message ?: "无法更新待发送记录") }
            }.setNegativeButton("关闭", null).show()
        if (entry.reason.isNotBlank()) showErrorBanner(entry.reason)
    }

    private fun showConnectionDetails() {
        val target = client
        val text = "${hostState.summary()}\n\n${target?.connectionDetails() ?: "登录 SCA 后连接远程主机"}"
        AlertDialog.Builder(this).setTitle("连接详情").setMessage(text)
            .setPositiveButton("关闭", null)
            .setNegativeButton("重新连接") { _, _ -> if (client != null) client?.connect() else retryWorkspace() }
            .setNeutralButton("待发送消息") { _, _ -> showOutbox() }.show()
    }

    private fun decodePreview(file: File): Bitmap {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(file.absolutePath, bounds)
        if (bounds.outWidth < 1 || bounds.outHeight < 1) throw IOException("图片格式暂不支持预览，可下载后打开")
        var sample = 1
        while (maxOf(bounds.outWidth, bounds.outHeight) / sample > 2048) sample *= 2
        return BitmapFactory.decodeFile(file.absolutePath, BitmapFactory.Options().apply { inSampleSize = sample })
            ?: throw IOException("无法解码图片")
    }

    private fun applyHosts(next: MingHostState) {
        hostState = next
        client?.updateHost(next)
        renderHosts()
    }

    private fun renderHosts() {
        if (localMode) {
            hostStatus.visibility = View.VISIBLE
            hostStatus.text = "手机本机 · Ming OS Lite  · 返回远程 ›"
            return
        }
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

    override fun onResume() {
        super.onResume()
        if (::petDock.isInitialized) updatePetStatus(currentPetStatus)
    }

    override fun onStop() {
        petAnimation?.stop()
        super.onStop()
    }

    override fun onDestroy() {
        navigationDialog.dismiss()
        filePreviewDialog?.dismiss()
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
