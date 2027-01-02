package systems.ming.assistant

import org.junit.Assert.*
import org.junit.Test
import java.util.Base64

class MingManifestSignatureTest {
    private fun bytes(hex: String) = hex.chunked(2).map { it.toInt(16).toByte() }.toByteArray()

    @Test
    fun verifiesRfc8032VectorAndRejectsChangedMessageAndSignature() {
        val spki = bytes("302a300506032b6570032100d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        val key = Base64.getEncoder().encodeToString(spki)
        val signature = bytes("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155" +
            "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        assertTrue(MingManifestSignature.verify(key, byteArrayOf(), signature))
        assertFalse(MingManifestSignature.verify(key, byteArrayOf(1), signature))
        assertFalse(MingManifestSignature.verify(key, byteArrayOf(), signature.copyOf(63)))
        signature[0] = (signature[0].toInt() xor 1).toByte()
        assertFalse(MingManifestSignature.verify(key, byteArrayOf(), signature))
    }

    @Test
    fun rejectsWrongAlgorithmAndMalformedSpki() {
        for (spki in listOf(byteArrayOf(), bytes("302a300506032b6571032100" + "00".repeat(32)))) {
            assertThrows(IllegalArgumentException::class.java) {
                MingManifestSignature.verify(Base64.getEncoder().encodeToString(spki), byteArrayOf(), ByteArray(64))
            }
        }
    }
}
