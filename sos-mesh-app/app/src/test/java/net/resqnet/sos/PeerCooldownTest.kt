package net.resqnet.sos

import net.resqnet.sos.ble.PeerCooldown
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PeerCooldownTest {
    private val c = PeerCooldown(successCooldownMs = 30_000, failureBaseMs = 5_000, failureMaxMs = 40_000)

    @Test fun unknownPeerCanConnect() {
        assertTrue(c.canConnect("aa", 0))
    }

    @Test fun oneContactAtATimePerPeer() {
        assertTrue(c.tryBegin("aa", 0))
        assertFalse(c.tryBegin("aa", 1))
        assertTrue(c.inContact("aa"))
        assertTrue(c.tryBegin("bb", 1)) // other peers are independent
    }

    @Test fun cooldownAfterSuccess() {
        c.tryBegin("aa", 0)
        c.end("aa", success = true, nowMs = 1_000)
        assertFalse(c.canConnect("aa", 30_999))
        assertTrue(c.canConnect("aa", 31_000))
    }

    @Test fun exponentialBackoffAfterFailures() {
        var now = 0L
        val waits = (1..5).map {
            assertTrue(c.tryBegin("aa", now))
            c.end("aa", success = false, nowMs = now)
            val wait = c.nextAllowedMs("aa") - now
            now = c.nextAllowedMs("aa")
            wait
        }
        assertEquals(listOf(5_000L, 10_000L, 20_000L, 40_000L, 40_000L), waits)
        assertEquals(5, c.failures("aa"))
        c.tryBegin("aa", now)
        c.end("aa", success = true, nowMs = now)
        assertEquals(0, c.failures("aa"))
    }

    @Test fun resetClearsWaitButNotAnActiveContact() {
        c.tryBegin("aa", 0)
        c.reset("aa")
        assertFalse(c.canConnect("aa", 0))
        c.end("aa", success = true, nowMs = 0)
        c.reset("aa")
        assertTrue(c.canConnect("aa", 1))
    }
}
