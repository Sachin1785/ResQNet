package net.resqnet.sos

import net.resqnet.sos.gateway.BackoffPolicy
import net.resqnet.sos.gateway.UploadResult
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.random.Random

class BackoffPolicyTest {
    @Test fun doublesFromBaseAndCaps() {
        val p = BackoffPolicy(baseMs = 10_000, maxMs = 60_000, factor = 2.0)
        assertEquals(0, p.delayMs(0))
        assertEquals(10_000, p.delayMs(1))
        assertEquals(20_000, p.delayMs(2))
        assertEquals(40_000, p.delayMs(3))
        assertEquals(60_000, p.delayMs(4))
        assertEquals(60_000, p.delayMs(1_000)) // no overflow for huge attempt counts
    }

    @Test fun jitterStaysWithinBounds() {
        val p = BackoffPolicy(baseMs = 10_000, maxMs = 600_000, jitter = 0.2, random = Random(7))
        repeat(200) {
            val d = p.delayMs(2)
            assertTrue("delay $d", d in 16_000..24_000)
        }
    }

    @Test fun neverExceedsMaxWithJitter() {
        val p = BackoffPolicy(baseMs = 1_000, maxMs = 5_000, jitter = 0.5, random = Random(1))
        repeat(200) { assertTrue(p.delayMs(10) <= 5_000) }
    }

    @Test(expected = IllegalArgumentException::class)
    fun rejectsBadConfig() {
        BackoffPolicy(baseMs = 10, maxMs = 5)
    }

    @Test fun retryableUploadResults() {
        assertTrue(UploadResult.NetworkError("timeout").retryable)
        assertTrue(UploadResult.HttpError(503).retryable)
        assertTrue(UploadResult.HttpError(429).retryable)
        assertFalse(UploadResult.HttpError(401).retryable)
        assertFalse(UploadResult.HttpError(400).retryable)
        assertFalse(UploadResult.NoCredentials.retryable)
        assertFalse(UploadResult.Uploaded(3, 3, 0).retryable)
        assertTrue(UploadResult.HttpError(401).describe().contains("clock"))
    }
}
