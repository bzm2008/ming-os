package systems.ming.assistant

import org.junit.Assert.assertEquals
import org.junit.Test

class NestedCornersTest {
    @Test fun distanceBandsAndClamping() {
        for ((distance, expected) in listOf(0f to 16f, 8f to 8f, 12f to 8f, 20f to 8f,
            26f to 7f, 32f to 6f, 40f to 6f)) {
            assertEquals(expected, nestedRadius(16f, distance, 6f, 80f), .001f)
        }
        assertEquals(5f, nestedRadius(16f, 1f, 6f, 10f), .001f)
        assertEquals(8f, nestedRadius(16f, 16f, 0f, 80f), .001f)
    }
}
