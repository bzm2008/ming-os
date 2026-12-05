package systems.ming.assistant

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

internal class ScaTokenStore(context: Context) {
    private val file = AtomicFile(File(context.noBackupFilesDir, "sca-bearer"))
    private val alias = "ming-sca-bearer"
    private val algorithm = "AES/GCM/NoPadding"
    private val nonceSize = 12

    private fun keys() = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    fun read(): String? {
        val value = try { file.readFully() } catch (_: java.io.FileNotFoundException) { return null }
        require(value.size > nonceSize)
        val key = keys().getKey(alias, null) as SecretKey
        return Cipher.getInstance(algorithm).run {
            init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, value, 0, nonceSize))
            doFinal(value, nonceSize, value.size - nonceSize).decodeToString()
        }
    }

    fun write(token: String) {
        val key = (keys().getKey(alias, null) as? SecretKey) ?: KeyGenerator.getInstance(
            KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore"
        ).run {
            init(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build())
            generateKey()
        }
        val cipher = Cipher.getInstance(algorithm).apply { init(Cipher.ENCRYPT_MODE, key) }
        require(cipher.iv.size == nonceSize)
        val value = cipher.iv + cipher.doFinal(token.encodeToByteArray())
        val output = file.startWrite()
        try {
            output.write(value)
            file.finishWrite(output)
        } catch (error: Exception) {
            file.failWrite(output)
            throw error
        }
    }

    fun clear() {
        file.delete()
        keys().deleteEntry(alias)
    }
}
