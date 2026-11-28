package systems.ming.assistant

import android.util.Base64
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.math.BigDecimal
import java.security.KeyFactory
import java.security.Signature
import java.security.spec.X509EncodedKeySpec
import java.util.concurrent.TimeUnit

internal data class MingUpdateResult(
    val message: String,
    val actionUrl: HttpUrl? = null,
    val sha256: String? = null,
    val verified: Boolean = false
)

/** Reads the Scallion release manifest. Only a manifest that passes Ed25519 verification is described as signed. */
internal class MingUpdateChecker(
    private val manifestUrl: HttpUrl = "https://sca-hub.cn/api/ming-tea/update".toHttpUrl(),
    private val publicKey: String = BuildConfig.MING_RELEASE_PUBLIC_KEY
) {
    private val http = OkHttpClient.Builder().callTimeout(12, TimeUnit.SECONDS).followRedirects(false).build()

    suspend fun check(currentVersion: String): MingUpdateResult = withContext(Dispatchers.IO) {
        val manifest = try {
            http.newCall(Request.Builder().url(manifestUrl).header("Accept", "application/json")
                .header("Cache-Control", "no-store").build()).execute().use { response ->
                if (response.code == 404) return@withContext MingUpdateResult("服务器尚未发布更新清单")
                if (!response.isSuccessful) return@withContext MingUpdateResult("更新服务器返回 HTTP ${response.code}")
                val raw = response.body?.string().orEmpty()
                if (raw.length > 256 * 1024) return@withContext MingUpdateResult("更新清单过大，已忽略")
                JSONObject(raw)
            }
        } catch (_: java.io.IOException) {
            return@withContext MingUpdateResult("无法连接 Scallion 更新服务器")
        } catch (_: org.json.JSONException) {
            return@withContext MingUpdateResult("更新清单格式无效")
        }
        val verification = verify(manifest)
        if (verification == Verification.INVALID) return@withContext MingUpdateResult("更新清单签名无效，已忽略其中的下载地址")
        val latest = manifest.optString("version")
        val comparison = compareVersions(latest, currentVersion)
            ?: return@withContext MingUpdateResult("更新清单缺少有效版本号")
        val verified = verification == Verification.VERIFIED
        val asset = manifest.optJSONObject("platforms")?.optJSONObject("android-aarch64")?.let(::asset)
        val note = when (verification) {
            Verification.VERIFIED -> "清单 Ed25519 签名已验证"
            Verification.NO_KEY -> "未验签：此安装包未内置发布公钥"
            else -> "未验签：此系统不支持 Ed25519 校验"
        }
        when {
            comparison <= 0 -> MingUpdateResult("已是最新版本（当前 $currentVersion，服务器 $latest）· $note", verified = verified)
            asset == null -> MingUpdateResult("服务器最新版本 $latest 暂无 Android 安装包 · $note", verified = verified)
            !verified -> MingUpdateResult("服务器报告版本 $latest · $note\n请通过铭荼官网查看已发布的安装包",
                "https://sca-hub.cn/ming-tea".toHttpUrl())
            else -> MingUpdateResult("发现新版本 $latest（当前 $currentVersion）· $note\n下载后请核对 SHA-256：${asset.second}",
                asset.first, asset.second, verified)
        }
    }

    private enum class Verification { VERIFIED, INVALID, NO_KEY, UNSUPPORTED }

    private fun verify(manifest: JSONObject): Verification {
        val key = publicKey.trim()
        if (key.isEmpty()) return Verification.NO_KEY
        val signature = manifest.optString("manifest_signature")
        if (!Regex("[A-Za-z0-9_-]{86}").matches(signature)) return Verification.INVALID
        val verifier = try {
            val spki = Base64.decode(key, Base64.DEFAULT)
            val publicKey = KeyFactory.getInstance("Ed25519").generatePublic(X509EncodedKeySpec(spki))
            Signature.getInstance("Ed25519").apply { initVerify(publicKey) }
        } catch (_: Exception) {
            return Verification.UNSUPPORTED
        }
        val body = JSONObject(manifest.toString()).apply { remove("manifest_signature") }
        return try {
            verifier.update(canonicalJson(body).toByteArray(Charsets.UTF_8))
            if (verifier.verify(Base64.decode(signature, Base64.URL_SAFE or Base64.NO_PADDING or Base64.NO_WRAP)))
                Verification.VERIFIED else Verification.INVALID
        } catch (_: Exception) {
            Verification.INVALID
        }
    }

    companion object {
        fun asset(value: JSONObject): Pair<HttpUrl, String>? {
            val url = value.optString("url").toHttpUrlOrNull() ?: return null
            val sha = value.optString("sha256")
            if (url.scheme != "https" || url.username.isNotEmpty() || url.password.isNotEmpty() || url.fragment != null ||
                !Regex("[a-f0-9]{64}").matches(sha) || value.optLong("size", 0) < 1) return null
            return url to sha
        }

        fun compareVersions(left: String, right: String): Int? {
            fun parts(value: String): List<Long>? {
                val match = Regex("^v?(\\d+)(?:\\.(\\d+))?(?:\\.(\\d+))?(?:[-+].*)?$").find(value.trim()) ?: return null
                return match.groupValues.drop(1).map { it.ifEmpty { "0" }.toLongOrNull() ?: return null }
            }
            val a = parts(left) ?: return null
            val b = parts(right) ?: return null
            for (index in a.indices) if (a[index] != b[index]) return if (a[index] > b[index]) 1 else -1
            return 0
        }

        /** Same canonical form as lib/release-manifest.mjs: sorted keys, JSON.stringify scalars. */
        fun canonicalJson(value: Any?): String = when (value) {
            null, JSONObject.NULL -> "null"
            is JSONObject -> value.keys().asSequence().sorted().joinToString(",", "{", "}") { key ->
                quote(key) + ":" + canonicalJson(value.opt(key))
            }
            is JSONArray -> (0 until value.length()).joinToString(",", "[", "]") { canonicalJson(value.opt(it)) }
            is String -> quote(value)
            is Boolean -> value.toString()
            is Int, is Long -> value.toString()
            is Double -> if (value % 1.0 == 0.0 && kotlin.math.abs(value) < 1e21) value.toLong().toString() else value.toString()
            is BigDecimal -> value.stripTrailingZeros().toPlainString()
            is Number -> value.toString()
            else -> quote(value.toString())
        }

        private fun quote(value: String): String = buildString {
            append('"')
            for (character in value) when (character) {
                '"' -> append("\\\"")
                '\\' -> append("\\\\")
                '\b' -> append("\\b")
                '\u000c' -> append("\\f")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                else -> if (character.code < 0x20) append(String.format("\\u%04x", character.code)) else append(character)
            }
            append('"')
        }
    }
}
