package systems.ming.assistant

import android.os.SystemClock
import kotlinx.coroutines.suspendCancellableCoroutine
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit
import java.util.UUID
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

private val json = "application/json".toMediaType()
internal val imId = Regex("[A-Za-z0-9_-]{1,160}")

internal data class ImAccess(val hub: HttpUrl, val token: String, val expiresAt: Long? = null)

internal data class ScaWorkspace(
    val access: ImAccess,
    val userId: String,
    val username: String
)

internal data class ScaUsage(
    val planName: String,
    val used: Double?,
    val limit: Double?,
    val remaining: Double?,
    val currency: String?,
    val autoFreeRemaining: Long?,
    val paid: Boolean,
    val mode: String = if (paid) "paid" else "free"
)

internal data class ScaModel(
    val id: String,
    val name: String,
    val available: Boolean,
    val billingMode: String? = null,
    val billingHint: String? = null,
    val currency: String? = null,
    val priceBasis: String? = null,
    val requiresTier: String? = null,
    val paygInputPer1m: Double? = null,
    val paygOutputPer1m: Double? = null,
    val inputPrice: Double? = null,
    val outputPrice: Double? = null,
    val callPrice: Double? = null,
    val paygCallPrice: Double? = null,
    val billingUnit: String? = null
)

internal data class ScaDevice(
    val code: String,
    val userCode: String,
    val verification: HttpUrl,
    val interval: Long,
    val expiresAt: Long
)

internal class ScaLoginExpired : IOException("SCA 登录已过期，请重新授权。")
internal class ScaRequestDenied : IOException("当前账户无权执行此操作，请检查套餐权限或联系管理员。")
internal class ScaQuotaExceeded : IOException("按量付费额度或请求频率已达上限，请检查主站账户用量后重试。")
internal class ScaCreditBalanceEmpty : IOException("按量余额不足，请到主站充值，或切换到 Free 模型后重试。")
internal class ScaRequestConflict : IOException("请求状态已变化，请刷新后重试。")
internal class ScaToolsUnavailable : IOException("当前套餐暂时没有可用的工具调用模型，请更换模型或稍后重试。")
internal class ImTicketRejected : IOException("IM 票据已失效，请重新连接。")
internal class HostsUnsupported : IOException("云端服务暂不支持运行主机列表。")
internal class HostNotFound : IOException("这台主机尚未登记，列表已刷新。")

internal class MingScaClient(private val origin: HttpUrl = "https://sca-hub.cn/".toHttpUrl()) {
    private val http = OkHttpClient.Builder()
        .callTimeout(15, TimeUnit.SECONDS)
        .followRedirects(false)
        .build()

    suspend fun startDeviceLogin(): ScaDevice {
        val result = request(sca("device"), "暂时无法开始 SCA 授权。", post = true)
        val code = result.getString("deviceCode").also { require(imId.matches(it)) }
        val verification = result.getString("verificationUrl").toHttpUrl()
        require(verification.scheme == origin.scheme && verification.host == origin.host &&
            verification.port == origin.port && verification.username.isEmpty() && verification.password.isEmpty())
        return ScaDevice(code, result.getString("userCode"), verification,
            result.optLong("interval", 3).coerceIn(2, 30) * 1000,
            SystemClock.elapsedRealtime() + result.optLong("expiresIn", 600).coerceIn(1, 600) * 1000)
    }

    suspend fun pollDevice(device: ScaDevice): JSONObject =
        request(sca("device", device.code), "正在等待 SCA 授权响应。")

    suspend fun exchange(bearer: String): ScaWorkspace {
        val result = request(sca("im", "session"), "SCA 暂时无法连接个人 IM 工作区。", bearer, post = true, scaBearer = true)
        val target = result.getString("hubUrl").toHttpUrl()
        require(isImOrigin(target) && target.encodedPath == "/")
        val token = result.getString("token").also { require(isBearer(it)) }
        val user = result.getJSONObject("user")
        val id = user.getString("id").also { require(imId.matches(it)) }
        val expiresIn = result.getLong("expiresIn").also { require(it in 1..300) }
        val expiresAt = SystemClock.elapsedRealtime() + expiresIn * 1000
        return ScaWorkspace(ImAccess(target, token, expiresAt), id, user.optString("username"))
    }

    suspend fun sessions(access: ImAccess): List<MingSession> {
        val value = request(access.hub.resolve("/api/sessions")!!, "会话列表读取失败。", access.token)
        val items = value.getJSONArray("sessions")
        return (0 until items.length()).map { index ->
            val item = items.getJSONObject(index)
            MingSession(item.getString("id").also { require(imId.matches(it)) }, item.optString("title", "新的对话"))
        }
    }

    suspend fun createSession(access: ImAccess): MingSession {
        val item = request(access.hub.resolve("/api/sessions")!!, "暂时无法新建会话。", access.token, post = true)
        return MingSession(item.getString("id").also { require(imId.matches(it)) }, item.optString("title", "新的对话"))
    }

    suspend fun hosts(access: ImAccess): MingHostState = MingHostState.parse(hostRequest(access, null))

    suspend fun selectHost(access: ImAccess, hostId: String): MingHostState {
        require(imId.matches(hostId))
        return MingHostState.parse(hostRequest(access, hostId))
    }

    suspend fun workspace(access: ImAccess): WorkspaceSnapshot =
        WorkspaceSnapshot.fromJson(workspaceRequest(access, "GET", null))

    suspend fun workspaceAction(
        access: ImAccess,
        action: String,
        payload: JSONObject,
        requestId: String = "workspace-${UUID.randomUUID()}"
    ): WorkspaceActionState {
        val value = workspaceRequest(access, "POST", WorkspaceActionRequest.toJson(action, payload, requestId))
        return WorkspaceActionState(
            id = value.optString("id", requestId),
            action = value.optString("action", action),
            status = value.optString("status", "queued"),
            error = value.optString("error")
        )
    }

    /** GET or PUT /api/hosts with the short-lived IM ticket. Legacy Workers answer 404 not_found. */
    private suspend fun hostRequest(access: ImAccess, hostId: String?): JSONObject =
        suspendCancellableCoroutine { result ->
            val url = access.hub.resolve("/api/hosts")!!
            val request = Request.Builder().url(url).header("Cache-Control", "no-store")
                .header("Authorization", "Bearer ${access.token}").apply {
                    if (hostId != null) put(JSONObject().put("hostId", hostId).toString().toRequestBody(json))
                }.build()
            val call = http.newCall(request)
            result.invokeOnCancellation { call.cancel() }
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, error: IOException) =
                    result.resumeWithException(IOException("暂时无法读取运行主机。"))

                override fun onResponse(call: Call, response: Response) {
                    val outcome = try {
                        response.use {
                            val body = try { JSONObject(it.body?.string().orEmpty()) } catch (_: Exception) { JSONObject() }
                            when {
                                it.code == 401 -> throw ImTicketRejected()
                                it.code == 403 -> throw IOException("当前票据无权切换运行主机。")
                                it.code == 404 && body.optString("error") == "host_not_found" -> throw HostNotFound()
                                it.code == 404 || it.code == 405 -> throw HostsUnsupported()
                                !it.isSuccessful -> throw IOException("暂时无法读取运行主机。")
                                else -> body
                            }
                        }
                    } catch (failure: IOException) {
                        result.resumeWithException(failure)
                        return
                    }
                    result.resume(outcome)
                }
            })
        }

    private suspend fun workspaceRequest(access: ImAccess, method: String, body: JSONObject?): JSONObject =
        suspendCancellableCoroutine { result ->
            val url = access.hub.resolve("/api/workspace")!!
            val request = Request.Builder().url(
                if (method == "GET") url else access.hub.resolve("/api/workspace/action")!!
            ).header("Cache-Control", "no-store")
                .header("Authorization", "Bearer ${access.token}")
                .method(method, body?.toString()?.toRequestBody(json))
                .build()
            val call = http.newCall(request)
            result.invokeOnCancellation { call.cancel() }
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, error: IOException) =
                    result.resumeWithException(IOException("工作区暂时无法读取。"))

                override fun onResponse(call: Call, response: Response) {
                    val outcome = try {
                        response.use {
                            val value = try { JSONObject(it.body?.string().orEmpty()) } catch (_: Exception) { JSONObject() }
                            when {
                                it.code == 401 -> throw ImTicketRejected()
                                it.code == 403 -> throw IOException("当前票据无权访问工作区。")
                                !it.isSuccessful -> throw IOException(value.optString("message", "工作区操作失败。"))
                                else -> value
                            }
                        }
                    } catch (failure: IOException) {
                        result.resumeWithException(failure)
                        return
                    }
                    result.resume(outcome)
                }
            })
        }

    suspend fun usage(bearer: String): ScaUsage {
        val url = origin.newBuilder().addPathSegments("api/dev-api/software-auto/v1/usage").build()
        val value = request(url, "暂时无法读取主站套餐用量。", bearer, scaBearer = true)
        val mode = value.optString("mode").ifBlank {
            value.optJSONObject("tier")?.optString("key").orEmpty().ifBlank { value.optJSONObject("plan")?.optString("key").orEmpty() }
        }
        val paid = mode == "paid"
        val quota = if (paid) value.optJSONObject("quota") else value.optJSONObject("quota") ?: value
        val plan = if (paid) value.optJSONObject("tier") else value.optJSONObject("plan")
        val autoFree = value.optJSONObject("auto_free")
        return ScaUsage(
            planName = plan?.optString("name")?.takeIf(String::isNotBlank)
                ?: plan?.optString("key")?.takeIf(String::isNotBlank)
                ?: when (mode) { "paid" -> "付费套餐"; "payg" -> "按量付费"; else -> "免费套餐" },
            used = quota?.firstFinite("used_rmb", "monthly_used", "used"),
            limit = quota?.firstFinite("budget_rmb", "monthly_limit", "limit"),
            remaining = quota?.firstFinite("remaining_rmb", "monthly_remaining", "remaining"),
            currency = if (paid) "CNY" else null,
            autoFreeRemaining = autoFree?.optLong("remaining")?.takeIf { autoFree.has("remaining") },
            paid = paid,
            mode = mode
        )
    }

    suspend fun models(bearer: String): List<ScaModel> {
        val url = origin.newBuilder().addPathSegments("api/dev-api/software-auto/v1/models").build()
        val value = request(url, "暂时无法读取主站模型列表。", bearer, scaBearer = true)
        val data = value.optJSONArray("data") ?: throw IOException("主站模型列表格式无效。")
        val models = (0 until data.length()).mapNotNull { index -> parseModel(data.optJSONObject(index)) }.take(100)
        return models
    }

    private fun sca(vararg path: String): HttpUrl = origin.newBuilder().addPathSegments("api/ming-agent/auth").apply {
        path.forEach { addPathSegment(it) }
    }.build()

    private suspend fun request(url: HttpUrl, errorText: String, bearer: String? = null,
                                post: Boolean = false, scaBearer: Boolean = false): JSONObject =
        suspendCancellableCoroutine { result ->
            val request = Request.Builder().url(url).header("Cache-Control", "no-store").apply {
                bearer?.let { header("Authorization", "Bearer $it") }
                if (post) post("{}".toRequestBody(json))
            }.build()
            val call = http.newCall(request)
            result.invokeOnCancellation { call.cancel() }
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, error: IOException) = result.resumeWithException(IOException(errorText))

                override fun onResponse(call: Call, response: Response) {
                    val value = try {
                        response.use {
                            val body = it.body?.string().orEmpty()
                            val errorCode = try { JSONObject(body).optJSONObject("error")?.optString("code") } catch (_: Exception) { null }
                            if (bearer != null) {
                                mapScaHttpError(it.code, errorCode, scaBearer)?.let { failure -> throw failure }
                            }
                            if (!it.isSuccessful) throw IOException(errorText)
                            JSONObject(body.ifEmpty { throw IOException(errorText) })
                        }
                    } catch (failure: IOException) {
                        result.resumeWithException(failure)
                        return
                    } catch (_: Exception) {
                        result.resumeWithException(IOException(errorText))
                        return
                    }
                    result.resume(value)
                }
            })
        }

    companion object {
        internal fun mapScaHttpError(status: Int, errorCode: String?, scaBearer: Boolean): IOException? {
            if (!scaBearer) return if (status == 401 || status == 403) ImTicketRejected() else null
            return when {
                status == 401 || errorCode == "expired" -> ScaLoginExpired()
                status == 403 || errorCode == "denied" -> ScaRequestDenied()
                status == 402 || errorCode == "credit_balance_empty" -> ScaCreditBalanceEmpty()
                status == 409 || errorCode == "conflict" -> ScaRequestConflict()
                status == 429 || errorCode == "quota" -> ScaQuotaExceeded()
                errorCode == "software_tools_unavailable" -> ScaToolsUnavailable()
                else -> null
            }
        }

        internal fun parseModel(item: JSONObject?): ScaModel? {
            item ?: return null
            val id = item.optString("id").takeIf { it.isNotBlank() && it.length <= 256 } ?: return null
            fun text(key: String, limit: Int): String? = item.optString(key).takeIf {
                it.isNotBlank() && it.length <= limit && it.none(Char::isISOControl)
            }
            fun price(key: String): Double? = if (!item.has(key) || item.isNull(key)) null
                else item.optDouble(key).takeIf { it.isFinite() && it >= 0 && it < 1e12 }
            return ScaModel(
                id = id,
                name = text("display_name", 256) ?: id,
                available = !item.has("available") || item.optBoolean("available", true),
                billingMode = text("billing_mode", 24),
                billingHint = text("billing_hint", 160),
                currency = text("currency", 8),
                priceBasis = text("price_basis", 64),
                billingUnit = text("billing_unit", 64),
                inputPrice = price("input_price"),
                outputPrice = price("output_price"),
                callPrice = price("call_price"),
                paygCallPrice = price("call_rmb"),
                requiresTier = text("requires_tier", 32),
                paygInputPer1m = price("payg_input_per_1m"),
                paygOutputPer1m = price("payg_output_per_1m")
            )
        }

        private fun JSONObject.firstFinite(vararg keys: String): Double? = keys.firstNotNullOfOrNull { key ->
            if (!has(key) || isNull(key)) return@firstNotNullOfOrNull null
            optDouble(key).takeIf(Double::isFinite)
        }

        fun isBearer(value: String): Boolean = value.length in 1..8192 && value.all { it.code in 33..126 }

        private fun isImOrigin(url: HttpUrl): Boolean = url.scheme == "https" &&
            url.username.isEmpty() && url.password.isEmpty() && url.query == null && url.fragment == null

        fun legacyAccess(url: String, token: String): ImAccess? {
            val target = url.toHttpUrlOrNull() ?: return null
            return if (isImOrigin(target) && isBearer(token)) ImAccess(target, token) else null
        }
    }
}
