package systems.ming.assistant

import android.animation.ValueAnimator
import android.content.ActivityNotFoundException
import android.content.Intent
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Bundle
import android.os.SystemClock
import android.text.SpannableString
import android.text.Spanned
import android.text.style.RelativeSizeSpan
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.ArrayAdapter
import android.widget.EditText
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
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.IOException
import java.text.NumberFormat
import java.util.Locale

class MainActivity : AppCompatActivity() {
    companion object {
        private const val MAIN_SESSION_ID = "main"
        private const val MAIN_SESSION_TITLE = "与铭荼的对话"
    }

    private data class BubbleRow(
        val container: LinearLayout,
        val senderView: TextView,
        val bodyView: TextView,
        val sender: String
    )

    private lateinit var titleView: TextView
    private lateinit var status: TextView
    private lateinit var hostStatus: TextView
    private lateinit var runStatus: TextView
    private lateinit var sendError: TextView
    private lateinit var transcript: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var message: EditText
    private lateinit var stop: Button
    private lateinit var sessions: Button
    private lateinit var send: Button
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
    private var client: MingImClient? = null
    private var largeFont = false
    private val rows = mutableMapOf<String, BubbleRow>()

    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        enableEdgeToEdge()
        setContentView(R.layout.activity_main)
        val layout = findViewById<View>(R.id.mingLayout)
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
        tokenStore = ScaTokenStore(this)

        largeFont = prefs.getBoolean("large_font", false)
        applyFontSize()

        accountPanel.background = roundedBox(0xffffffff.toInt(), 0xffe2e5ea.toInt(), 10f)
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
        send.setOnClickListener {
            val value = message.text.toString()
            if (client?.sessionId == MAIN_SESSION_ID && !hostState.canSendMain) {
                showErrorBanner(hostState.summary())
                return@setOnClickListener
            }
            val id = client?.sendText(value, currentModelId)
            if (id != null) {
                showRunStatus("")
                sendError.visibility = View.GONE
                showMessage(MingMessage(0, id, "user", value, id))
                message.text.clear()
            }
        }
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
        sendError.visibility = View.GONE
        val device = sca.startDeviceLogin()
        status.text = "等待 SCA 授权"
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
            }
            override fun onError(message: String) {
                status.text = message
                showErrorBanner(message)
            }
            override fun onMessageRejected(id: String, text: String, reason: String) {
                showErrorBanner(reason)
                val row = rows.remove(id)
                if (message.text.isEmpty()) {
                    row?.let { transcript.removeView(it.container) }
                    message.setText(text)
                    message.setSelection(message.length())
                } else if (row != null) {
                    row.senderView.text = "我 · 发送失败"
                    row.bodyView.text = text
                }
                if (session.id == MAIN_SESSION_ID) refreshHosts()
            }
            override fun onMessage(message: MingMessage) { showMessage(message) }
            override fun onHosts(value: JSONObject) { applyHosts(MingHostState.parse(value)) }
            override fun onPresence() { if (hostState.availability != HostAvailability.UNSUPPORTED) refreshHosts() }
            override fun onLoginExpired() { clearAccount("SCA 登录已过期，请重新授权") }
            override fun onRunState(runId: String?, running: Boolean, label: String) {
                stop.isEnabled = running
                showRunStatus(label)
            }
        })
        updateControls()
        renderHosts()
        client?.connect()
        if (session.id == MAIN_SESSION_ID) refreshHosts()
    }

    private fun clearTranscript() {
        client?.close()
        client = null
        rows.clear()
        transcript.removeAllViews()
        message.text.clear()
        stop.isEnabled = false
        showRunStatus("")
        sendError.visibility = View.GONE
        sessions.text = "切换会话"
    }

    private fun showRunStatus(label: String) {
        runStatus.text = label
        runStatus.visibility = if (label.isBlank()) View.GONE else View.VISIBLE
    }

    private fun clearAccount(label: String) = runAccountJob { resetAccount(label) }

    private suspend fun resetAccount(label: String) {
        accountChange++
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
        updateModelButton()
        send.isEnabled = client != null
        sessions.isEnabled = authorized
        newSession.isEnabled = authorized
    }

    private fun showMessage(message: MingMessage) {
        val isUser = message.sender == "user"
        val senderLabel = if (isUser) "我" else "铭荼"
        val captionSize = if (largeFont) 14f else 12f
        val bodySize = if (largeFont) 18f else 16f
        val row = rows.getOrPut(message.id) {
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
            transcript.addView(wrapper)
            BubbleRow(wrapper, meta, bubble, message.sender)
        }
        row.senderView.text = senderLabel
        row.bodyView.text = message.text
        row.bodyView.contentDescription = "$senderLabel：${message.text}"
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
