package systems.ming.assistant

import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.SystemClock
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.activity.enableEdgeToEdge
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
import java.io.IOException
import java.text.NumberFormat
import java.util.Locale

class MainActivity : AppCompatActivity() {
    private lateinit var status: TextView
    private lateinit var runStatus: TextView
    private lateinit var sendError: TextView
    private lateinit var transcript: LinearLayout
    private lateinit var scroll: ScrollView
    private lateinit var message: EditText
    private lateinit var stop: Button
    private lateinit var sessions: Button
    private lateinit var send: Button
    private lateinit var login: Button
    private lateinit var logout: Button
    private lateinit var newSession: Button
    private lateinit var accountPanel: LinearLayout
    private lateinit var accountSummary: TextView
    private lateinit var usageProgress: ProgressBar
    private lateinit var usageCaption: TextView
    private lateinit var refreshUsage: Button
    private lateinit var selectModel: Button
    private lateinit var tokenStore: ScaTokenStore
    private val prefs by lazy { getSharedPreferences("ming", MODE_PRIVATE) }
    private val sca = MingScaClient()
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
    private val rows = mutableMapOf<String, TextView>()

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
        status = findViewById(R.id.status)
        runStatus = findViewById(R.id.runStatus)
        sendError = findViewById(R.id.sendError)
        transcript = findViewById(R.id.transcript)
        scroll = findViewById(R.id.transcriptScroll)
        message = findViewById(R.id.message)
        stop = findViewById(R.id.stop)
        sessions = findViewById(R.id.sessions)
        send = findViewById(R.id.send)
        login = findViewById(R.id.login)
        logout = findViewById(R.id.logout)
        newSession = findViewById(R.id.newSession)
        accountPanel = findViewById(R.id.accountPanel)
        accountSummary = findViewById(R.id.accountSummary)
        usageProgress = findViewById(R.id.usageProgress)
        usageCaption = findViewById(R.id.usageCaption)
        refreshUsage = findViewById(R.id.refreshUsage)
        selectModel = findViewById(R.id.selectModel)
        tokenStore = ScaTokenStore(this)
        login.setOnClickListener { if (bearer == null) startDeviceLogin() else retryWorkspace() }
        logout.setOnClickListener { clearAccount("已退出 SCA 账户") }
        send.setOnClickListener {
            val value = message.text.toString()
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
            bearer = withContext(Dispatchers.IO) { tokenStore.read() }?.takeIf(MingScaClient::isBearer)
            if (bearer != null) loadWorkspace()
            else {
                legacy = MingScaClient.legacyAccess(prefs.getString("hub_url", "").orEmpty(), prefs.getString("access_token", "").orEmpty())
                if (legacy != null) {
                    val id = prefs.getString("session_id", "main")?.takeIf(imId::matches) ?: "main"
                    openSession(MingSession(id, "切换会话"))
                } else status.text = "登录 SCA 后自动连接桌面主机"
            }
        }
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
                status.text = error.message ?: "暂时无法连接 SCA"
            } catch (_: Exception) {
                status.text = "无法读取 SCA 登录状态，请重新授权"
            } finally {
                login.isEnabled = true
                logout.isEnabled = true
                updateControls()
            }
        }
    }

    private fun startDeviceLogin() = runAccountJob {
        status.text = "正在向 SCA 申请设备授权"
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
        } finally {
            dialog.dismiss()
            if (bearer == null && status.text == "等待 SCA 授权") status.text = "已退出设备授权"
        }
    }

    private fun retryWorkspace() = runAccountJob { loadWorkspace() }

    private suspend fun loadWorkspace() {
        status.text = "正在查找 SCA 工作区"
        refreshAccountUsage()
        val items = withHubAccess(sca::sessions)
        val account = workspace ?: return
        val last = prefs.getString("session_${account.userId}", null)
        val selected = items.firstOrNull { it.id == last } ?: items.firstOrNull()
        if (selected != null) openSession(selected)
        else status.text = "已登录 ${account.username.ifBlank { "SCA" }}，可以新建会话"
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
        val items = withHubAccess(sca::sessions)
        if (items.isEmpty()) { status.text = "暂无会话，可以新建会话"; return@runSessionsJob }
        val epoch = accountChange
        AlertDialog.Builder(this).setTitle("切换会话")
            .setItems(items.map { it.title }.toTypedArray()) { _, index ->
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
            catch (error: IOException) { status.text = error.message ?: "会话操作失败" }
            catch (_: Exception) { status.text = "会话数据格式无效" }
        }
    }

    private fun openSession(session: MingSession) {
        clearTranscript()
        sessions.text = session.title
        val account = workspace
        prefs.edit().putString(if (account == null) "session_id" else "session_${account.userId}", session.id).apply()
        currentModelId = if (account == null) "auto" else
            prefs.getString(modelPreferenceKey(account.userId, session.id), "auto") ?: "auto"
        client = MingImClient(session.id, ::getAccess, ::invalidateTicket, object : MingImClient.Listener {
            override fun onState(state: String) { status.text = state }
            override fun onError(message: String) { status.text = message }
            override fun onMessageRejected(id: String, text: String, reason: String) {
                sendError.text = reason
                sendError.visibility = View.VISIBLE
                val row = rows.remove(id)
                if (message.text.isEmpty()) {
                    row?.let { transcript.removeView(it) }
                    message.setText(text)
                    message.setSelection(message.length())
                } else row?.text = "我（发送失败）：$text"
            }
            override fun onMessage(message: MingMessage) { showMessage(message) }
            override fun onLoginExpired() { clearAccount("SCA 登录已过期，请重新授权") }
            override fun onRunState(runId: String?, running: Boolean, label: String) {
                stop.isEnabled = running
                showRunStatus(label)
            }
        })
        updateControls()
        client?.connect()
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
        modelCatalog = listOf(ScaModel("auto", "Auto", true))
        currentModelId = "auto"
        bearer = null
        workspace = null
        legacy = null
        clearTranscript()
        updateControls()
        prefs.edit().remove("access_token").remove("hub_url").apply()
        withContext(Dispatchers.IO + NonCancellable) { tokenStore.clear() }
        status.text = label
    }

    private fun refreshAccountUsage() {
        val token = bearer ?: return
        usageJob?.cancel()
        val epoch = accountChange
        accountSummary.text = "正在读取主站套餐"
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
                if (modelCatalog.none { it.id == currentModelId && it.available }) currentModelId = "auto"
                updateModelButton()
                renderUsage(usage)
            } catch (expired: ScaLoginExpired) {
                if (epoch == accountChange) resetAccount(expired.message.orEmpty())
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                if (epoch == accountChange) {
                    accountSummary.text = currentUsage?.let { "${it.planName} · 用量暂不可用" }
                        ?: "主站套餐用量暂不可用"
                    usageCaption.visibility = View.GONE
                    usageProgress.visibility = View.GONE
                }
            } finally {
                if (epoch == accountChange) {
                    refreshUsage.isEnabled = bearer != null
                }
            }
        }
    }

    private fun renderUsage(usage: ScaUsage) {
        accountSummary.text = usage.planName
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
            usageProgress.visibility = View.GONE
            usageCaption.text = usage.remaining?.let {
                if (usage.paid) "剩余 ${money(it)}" else "本月剩余 ${count(it)} 次"
            } ?: "主站未返回可展示的额度"
        }
        usage.autoFreeRemaining?.let { usageCaption.append(" · Auto 免费 ${it} 次") }
        usageCaption.visibility = View.VISIBLE
    }

    private fun chooseModel() {
        val available = modelCatalog.filter { it.available }
        val selectedIndex = available.indexOfFirst { it.id == currentModelId }.coerceAtLeast(0)
        AlertDialog.Builder(this)
            .setTitle("当前会话模型")
            .setSingleChoiceItems(available.map { it.name }.toTypedArray(), selectedIndex) { dialog, index ->
                currentModelId = available[index].id
                val account = workspace
                val sessionId = client?.sessionId
                if (account != null && sessionId != null) {
                    prefs.edit().putString(modelPreferenceKey(account.userId, sessionId), currentModelId).apply()
                }
                updateModelButton()
                dialog.dismiss()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun modelPreferenceKey(userId: String, sessionId: String) = "model_${userId}_$sessionId"

    private fun updateModelButton() {
        val model = modelCatalog.firstOrNull { it.id == currentModelId }
        selectModel.text = "模型：${model?.name ?: "Auto"}"
        selectModel.visibility = if (bearer != null && client != null) View.VISIBLE else View.GONE
        selectModel.isEnabled = modelCatalog.any { it.available }
    }

    private fun money(value: Double): String = NumberFormat.getCurrencyInstance(Locale.CHINA).format(value)

    private fun count(value: Double): String = if (value % 1.0 == 0.0) {
        value.toLong().toString()
    } else {
        String.format(Locale.CHINA, "%.1f", value)
    }

    private fun updateControls() {
        val authorized = workspace != null || legacy != null
        login.visibility = if (authorized && (client != null || bearer == null)) View.GONE else View.VISIBLE
        login.text = if (bearer == null) "登录 SCA" else "重新连接"
        logout.visibility = if (bearer != null || legacy != null) View.VISIBLE else View.GONE
        accountPanel.visibility = if (bearer != null) View.VISIBLE else View.GONE
        refreshUsage.visibility = if (bearer != null) View.VISIBLE else View.GONE
        refreshUsage.isEnabled = bearer != null && usageJob?.isActive != true
        updateModelButton()
        send.isEnabled = client != null
        sessions.isEnabled = authorized
        newSession.isEnabled = authorized
    }

    private fun showMessage(message: MingMessage) {
        val row = rows.getOrPut(message.id) {
            TextView(this).apply {
                setTextColor(0xff1f2924.toInt())
                textSize = 16f
                setPadding(0, 10, 0, 10)
                transcript.addView(this)
            }
        }
        val sender = if (message.sender == "user") "我" else "铭荼"
        row.text = "$sender：${message.text}"
        scroll.post { scroll.fullScroll(ScrollView.FOCUS_DOWN) }
    }

    override fun onDestroy() {
        client?.close()
        usageJob?.cancel()
        super.onDestroy()
    }
}
