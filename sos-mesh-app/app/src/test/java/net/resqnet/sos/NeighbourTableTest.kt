package net.resqnet.sos

import net.resqnet.mesh.Advertisement
import net.resqnet.sos.ble.NeighbourTable
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class NeighbourTableTest {
    private fun adv(count: Int = 0, gateway: Boolean = false) =
        Advertisement(isGateway = gateway, lowBattery = false, carryingP0 = false, batteryPct = 80, gwScore = 0.0, bundleCount = count, nodeTag = 0xabcdef)

    @Test fun contactStartsOnceAndCountsDuration() {
        val t = NeighbourTable(timeoutMs = 30_000)
        assertTrue(t.onSeen("aa", "addr1", -60, adv(), 0).contactStarted)
        assertFalse(t.onSeen("aa", "addr2", -55, adv(), 10_000).contactStarted)
        assertEquals(10, t.contactSeconds("aa", 10_000))
        assertEquals("addr2", t.get("aa")!!.address) // address rotation follows the tag
        assertEquals(1, t.activeCount(10_000))
    }

    @Test fun expiresAfterSilenceAndRestartsContact() {
        val t = NeighbourTable(timeoutMs = 30_000)
        t.onSeen("aa", "a", -60, adv(), 0)
        t.onSeen("bb", "b", -70, adv(), 20_000)
        val gone = t.expire(31_000)
        assertEquals(listOf("aa"), gone.map { it.tag })
        assertEquals(1, t.activeCount(31_000))
        assertTrue(t.onSeen("aa", "a", -60, adv(), 40_000).contactStarted)
    }

    @Test fun reportsAdvertChanges() {
        val t = NeighbourTable()
        t.onSeen("aa", "a", -60, adv(count = 1), 0)
        assertFalse(t.onSeen("aa", "a", -60, adv(count = 1), 1_000).advertChanged)
        assertTrue(t.onSeen("aa", "a", -60, adv(count = 2), 2_000).advertChanged)
        assertTrue(t.onSeen("aa", "a", -60, adv(count = 2, gateway = true), 3_000).advertChanged)
    }

    @Test fun clearReturnsEveryone() {
        val t = NeighbourTable()
        t.onSeen("aa", "a", -60, adv(), 0)
        t.onSeen("bb", "b", -60, adv(), 0)
        assertEquals(setOf("aa", "bb"), t.clear().map { it.tag }.toSet())
        assertEquals(0, t.activeCount(0))
    }
}
