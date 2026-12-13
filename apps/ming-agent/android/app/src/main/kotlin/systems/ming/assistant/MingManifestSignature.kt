package systems.ming.assistant

import org.bouncycastle.crypto.params.Ed25519PublicKeyParameters
import org.bouncycastle.crypto.signers.Ed25519Signer
import java.util.Base64

/** RFC 8410 SPKI with lightweight verification, independent of Android's JCA providers. */
internal object MingManifestSignature {
    private val spkiPrefix = byteArrayOf(0x30, 0x2a, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x03, 0x21, 0x00)

    fun verify(publicKey: String, body: ByteArray, signature: ByteArray): Boolean {
        val spki = Base64.getDecoder().decode(publicKey.filterNot(Char::isWhitespace))
        require(spki.size == spkiPrefix.size + 32 && spki.copyOfRange(0, spkiPrefix.size).contentEquals(spkiPrefix)) {
            "Invalid Ed25519 release public key"
        }
        if (signature.size != 64) return false
        return Ed25519Signer().run {
            init(false, Ed25519PublicKeyParameters(spki, spkiPrefix.size))
            update(body, 0, body.size)
            verifySignature(signature)
        }
    }
}
