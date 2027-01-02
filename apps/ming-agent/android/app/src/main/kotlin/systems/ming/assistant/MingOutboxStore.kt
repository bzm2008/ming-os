package systems.ming.assistant

import android.content.Context
import android.util.AtomicFile
import java.io.File
import java.security.MessageDigest

internal class MingOutboxStore(context: Context, identity: String, session: String) {
    private val name = MessageDigest.getInstance("SHA-256")
        .digest("$identity\u0000$session".toByteArray()).joinToString("") { "%02x".format(it) }
    private val file = AtomicFile(File(context.noBackupFilesDir, "outbox-$name.json"))

    fun open(): MingOutbox {
        val raw = try { file.readFully().decodeToString() } catch (_: java.io.FileNotFoundException) { null }
        return MingOutbox(raw) { value ->
            val output = file.startWrite()
            try {
                output.write(value.toByteArray())
                file.finishWrite(output)
            } catch (error: Exception) {
                file.failWrite(output)
                throw error
            }
        }
    }
}
