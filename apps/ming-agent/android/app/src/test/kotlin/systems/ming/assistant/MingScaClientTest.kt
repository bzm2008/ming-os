package systems.ming.assistant

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.json.JSONObject

class MingScaClientTest {
    @Test
    fun updaterAcceptsOrderedManifestSourcesAndLegacySingleUrl() {
        assertEquals(
            listOf("https://gitee.example/latest.json", "https://github.example/latest.json", "https://sca.example/update"),
            MingUpdateChecker.parseManifestUrls(
                "https://gitee.example/latest.json, https://github.example/latest.json, https://sca.example/update, https://gitee.example/latest.json",
                "https://legacy.example/update"
            ).map { it.toString().trimEnd('/') }
        )
        assertEquals(
            listOf("https://legacy.example/update"),
            MingUpdateChecker.parseManifestUrls("", "https://legacy.example/update").map { it.toString().trimEnd('/') }
        )
    }

    @Test
    fun updaterOrdersVersionsAndPreviewPrecedence() {
        assertEquals(1, MingUpdateChecker.compareVersions("1.3.0-preview.2", "1.2.9"))
        assertEquals(-1, MingUpdateChecker.compareVersions("1.2.0-preview", "1.2.0"))
        assertEquals(0, MingUpdateChecker.compareVersions("v1.2.0", "1.2.0"))
    }

    @Test
    fun updaterRejectsNonHttpsAndCredentialBearingManifestSources() {
        assertEquals(
            listOf("https://good.example/update"),
            MingUpdateChecker.parseManifestUrls(
                "http://insecure.example/update,https://user:secret@bad.example/update,https://bad.example/update#fragment,https://good.example/update",
                ""
            ).map { it.toString().trimEnd('/') }
        )
    }

    @Test
    fun scaErrorsKeepAuthenticationAndBillingOutcomesDistinct() {
        assertEquals(ScaLoginExpired::class.java, MingScaClient.mapScaHttpError(401, "expired", true)?.javaClass)
        assertEquals(ScaRequestDenied::class.java, MingScaClient.mapScaHttpError(403, "denied", true)?.javaClass)
        assertEquals(ScaCreditBalanceEmpty::class.java,
            MingScaClient.mapScaHttpError(402, "credit_balance_empty", true)?.javaClass)
        assertEquals(ScaCreditBalanceEmpty::class.java,
            MingScaClient.mapScaHttpError(400, "credit_balance_empty", true)?.javaClass)
        assertEquals(ScaQuotaExceeded::class.java, MingScaClient.mapScaHttpError(429, "quota", true)?.javaClass)
        assertEquals(ScaRequestConflict::class.java, MingScaClient.mapScaHttpError(409, "conflict", true)?.javaClass)
        assertEquals(ScaToolsUnavailable::class.java,
            MingScaClient.mapScaHttpError(503, "software_tools_unavailable", true)?.javaClass)
        assertNull(MingScaClient.mapScaHttpError(503, "offline", true))
    }

    @Test
    fun imTicketRejectionsRemainSeparateFromScaAccountErrors() {
        assertEquals(ImTicketRejected::class.java, MingScaClient.mapScaHttpError(403, "denied", false)?.javaClass)
        assertNull(MingScaClient.mapScaHttpError(429, "quota", false))
    }

    @Test
    fun modelCatalogKeepsPublicPaygPriceAndTierMetadata() {
        val model = MingScaClient.parseModel(JSONObject("""
            {
              "id":"glm-5.3",
              "display_name":"GLM 5.3",
              "available":true,
              "billing_mode":"payg",
              "billing_hint":"按量付费，按实际用量扣费",
              "currency":"CNY",
              "price_basis":"per_1m_tokens",
              "billing_unit":"per_1m_tokens",
              "input_price":0.2,
              "output_price":0.8,
              "call_price":0.01,
              "call_rmb":0.01,
              "requires_tier":"pro",
              "payg_input_per_1m":0.2,
              "payg_output_per_1m":0.8,
              "private_field":"must not be projected"
            }
        """))

        assertEquals("payg", model?.billingMode)
        assertEquals("CNY", model?.currency)
        assertEquals("per_1m_tokens", model?.priceBasis)
        assertEquals("per_1m_tokens", model?.billingUnit)
        assertEquals(0.2, model?.inputPrice!!, 0.000001)
        assertEquals(0.8, model.outputPrice!!, 0.000001)
        assertEquals(0.01, model.callPrice!!, 0.000001)
        assertEquals(0.01, model.paygCallPrice!!, 0.000001)
        assertEquals("pro", model?.requiresTier)
        assertEquals(0.2, model?.paygInputPer1m!!, 0.000001)
        assertEquals(0.8, model.paygOutputPer1m!!, 0.000001)
    }
}
