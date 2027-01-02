package systems.ming.assistant

import android.content.ContentResolver
import android.net.Uri
import android.provider.OpenableColumns
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okio.BufferedSink
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.util.UUID
import java.util.concurrent.TimeUnit

private val fileId = Regex("[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
private const val maxFileSize = 50L * 1024 * 1024

data class MingFile(val id: String, val name: String, val mimeType: String, val size: Long, val hostId: String? = null) {
    companion object {
        fun parse(value: JSONObject?): MingFile? {
            if (value == null) return null
            val id = value.optString("id")
            val name = value.optString("name")
            val size = value.optLong("size", -1)
            if (!fileId.matches(id) || !safeName(name) || size !in 1..maxFileSize) return null
            val mime = value.optString("mimeType", "application/octet-stream")
            return MingFile(id, name, mime, size, value.optString("hostId").takeIf(imId::matches))
        }

        fun parseList(values: JSONArray?): List<MingFile> = (0 until minOf(5, values?.length() ?: 0))
            .mapNotNull { parse(values?.optJSONObject(it)) }

        fun safeName(name: String) = name.isNotBlank() && name.length <= 180 &&
            !name.startsWith(".") && !name.endsWith(".") && name == name.trim() &&
            name.none { it in "/\\:*?\"<>|" || it.code < 32 || it.code == 127 }
    }
}

internal data class PickedMingFile(val uri: Uri, val id: String = UUID.randomUUID().toString(), val name: String)

internal class MingFiles(private val resolver: ContentResolver) {
    private val http = OkHttpClient.Builder().followRedirects(false).followSslRedirects(false)
        .callTimeout(120, TimeUnit.SECONDS).build()

    fun picked(uri: Uri): PickedMingFile {
        val name = resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0)?.trim() else null
        } ?: "附件"
        if (!MingFile.safeName(name)) throw IOException("附件文件名无效")
        return PickedMingFile(uri, name = name)
    }

    private fun builder(access: ImAccess, session: String, id: String, host: String?): Request.Builder {
        val url = access.hub.resolve("/api/files/$id")!!.newBuilder()
            .addQueryParameter("session_id", session)
        if (host != null) url.addQueryParameter("host_id", host)
        return Request.Builder().url(url.build()).header("Authorization", "Bearer ${access.token}")
    }

    suspend fun upload(access: ImAccess, session: String, host: String?, file: PickedMingFile, cache: File): MingFile =
        withContext(Dispatchers.IO) {
            val temp = File.createTempFile("ming-upload-", ".tmp", cache)
            try {
                val size = input(file.uri).use { source ->
                    temp.outputStream().use { output ->
                        val buffer = ByteArray(32 * 1024)
                        var count = 0L
                        while (true) {
                            val next = source.read(buffer)
                            if (next < 0) break
                            count += next
                            if (count > maxFileSize) throw IOException("单个附件不能超过 50 MB")
                            output.write(buffer, 0, next)
                        }
                        count
                    }
                }
                if (size == 0L) throw IOException("附件是空文件")
                val body = object : RequestBody() {
                    override fun contentType() = "application/octet-stream".toMediaType()
                    override fun contentLength() = size
                    override fun writeTo(sink: BufferedSink) { temp.inputStream().use { input ->
                        val buffer = ByteArray(32 * 1024)
                        while (true) {
                            val next = input.read(buffer)
                            if (next < 0) break
                            sink.write(buffer, 0, next)
                        }
                    } }
                }
                val encodedName = Uri.encode(file.name)
                val request = builder(access, session, file.id, host).header("X-Ming-Filename", encodedName)
                    .header("X-Ming-File-Size", size.toString()).post(body).build()
                http.newCall(request).execute().use {
                    check(it.code, it.isSuccessful, "附件上传失败")
                    MingFile.parse(JSONObject(it.body?.string() ?: "{}")) ?: throw IOException("附件响应无效")
                }
            } finally {
                temp.delete()
            }
        }

    suspend fun download(access: ImAccess, session: String, file: MingFile, target: File) = withContext(Dispatchers.IO) {
        val request = builder(access, session, file.id, file.hostId).get().build()
        try {
            http.newCall(request).execute().use {
                check(it.code, it.isSuccessful, "无法读取附件")
                val body = it.body ?: throw IOException("附件为空")
                val length = body.contentLength()
                if (length >= 0 && length != file.size) throw IOException("附件长度不符")
                target.outputStream().use { result ->
                    val source = body.source()
                    val buffer = ByteArray(32 * 1024)
                    var count = 0L
                    while (true) {
                        val next = source.read(buffer)
                        if (next == -1) break
                        count += next
                        if (count > file.size) throw IOException("附件长度不符")
                        result.write(buffer, 0, next)
                    }
                    if (count != file.size) throw IOException("附件下载不完整")
                }
            }
        } catch (error: Exception) {
            target.delete()
            throw error
        }
    }

    private fun input(uri: Uri): InputStream = resolver.openInputStream(uri) ?: throw IOException("无法读取所选文件")

    private fun check(code: Int, ok: Boolean, fallback: String) {
        if (code == 401) throw ImTicketRejected()
        if (!ok) throw IOException("$fallback（HTTP $code）")
    }
}
