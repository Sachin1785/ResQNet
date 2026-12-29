package net.resqnet.sos

import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import net.resqnet.mesh.AckTier
import net.resqnet.mesh.Bundle
import net.resqnet.mesh.DropReason
import net.resqnet.mesh.ForwardingEngine
import net.resqnet.mesh.Priority
import net.resqnet.mesh.PriorityBuffer
import net.resqnet.mesh.ProtocolConfig
import net.resqnet.sos.data.BundleEntity
import net.resqnet.sos.data.MeshDatabase
import net.resqnet.sos.data.RoomBundleStore
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith

/** The Room store against mesh-core's BundleStore contract (KDoc of BundleStore.kt, behaviour of InMemoryBundleStore). */
@RunWith(AndroidJUnit4::class)
class RoomBundleStoreTest {
    private lateinit var db: MeshDatabase
    private lateinit var store: RoomBundleStore
    private var nowMs = 1_800_000_000_000L
    private val nowS get() = nowMs / 1000

    @Before fun setUp() {
        db = MeshDatabase.build(ApplicationProvider.getApplicationContext(), null)
        store = RoomBundleStore(db, selfOrigin = { "me" }, clockMs = { nowMs }, ackCache = 60)
    }

    @After fun tearDown() = db.close()

    private fun b(id: String, p: Priority = Priority.P0, createdAtMs: Long = nowMs, origin: String = "other", copies: Int = 4) =
        Bundle(id, p, "2026-12-29T10:00:00Z", 19.07, 72.87, "medical", origin, createdAtMs = createdAtMs, copies = copies)

    @Test fun putGetAndDuplicates() {
        assertTrue(store.put(b("a")))
        assertFalse(store.put(b("a")))
        assertEquals("a", store.get("a")!!.msgId)
        assertEquals(4, store.get("a")!!.copies)
        assertEquals(setOf("a"), store.ids())
        assertEquals(1, store.count())
        store.remove("a")
        assertNull(store.get("a"))
        assertEquals(0, store.count())
        assertTrue("removed (not delivered) ids may come back", store.put(b("a")))
    }

    @Test fun gatewayAckRemovesAndBlocksReentry() {
        store.put(b("a"))
        store.markAcked("a", AckTier.GATEWAY)
        assertNull(store.get("a"))
        assertTrue(store.isDelivered("a"))
        assertEquals(AckTier.GATEWAY, store.ackTier("a"))
        assertFalse(store.put(b("a")))
        assertEquals(listOf("a"), store.recentDelivered(10))
        store.markAcked("a", AckTier.LOCAL_RELAY) // never lowers
        assertEquals(AckTier.GATEWAY, store.ackTier("a"))
    }

    @Test fun markDeliveredWorksForUnknownIds() {
        store.markDelivered("never-held")
        assertTrue(store.isDelivered("never-held"))
        assertFalse(store.put(b("never-held")))
    }

    @Test fun ownBundleKeepsHistoryRow() = runBlocking {
        store.put(b("mine", origin = "me"))
        store.markDelivered("mine")
        assertNull(store.get("mine"))
        assertEquals(0, store.count())
        val row = store.observeMessages().first().single { it.msgId == "mine" }
        assertTrue(row.own)
        assertEquals(BundleEntity.STATE_DELIVERED, row.state)
        assertEquals("GATEWAY", row.tier)
    }

    @Test fun recentDeliveredIsNewestFirstAndCapped() {
        repeat(120) { i ->
            nowMs += 1
            store.markDelivered("d$i")
        }
        assertEquals(listOf("d119", "d118", "d117"), store.recentDelivered(3))
        store.trimDeliveredCache()
        assertEquals(60, store.recentDelivered(1_000).size)
        assertFalse(store.isDelivered("d0"))
        assertTrue(store.isDelivered("d119"))
    }

    @Test fun updateChangesCopiesOfLiveBundlesOnly() {
        store.put(b("a", copies = 8))
        assertTrue(store.update(b("a", copies = 4)))
        assertEquals(4, store.get("a")!!.copies)
        assertFalse(store.update(b("missing")))
    }

    @Test fun priorityBufferNeverEvictsP0ForLowerClasses() {
        val buffer = PriorityBuffer(ProtocolConfig(bufferCapacity = 3))
        listOf("p0a", "p0b", "p0c").forEachIndexed { i, id ->
            assertTrue(store.admit(b(id, createdAtMs = nowMs + i), buffer, nowS).accept)
        }
        val p2 = store.admit(b("p2", Priority.P2), buffer, nowS)
        assertFalse(p2.accept)
        assertEquals(DropReason.REJECTED_FULL, p2.dropReason)
        assertEquals(3, store.count())

        val p0 = store.admit(b("p0d", createdAtMs = nowMs + 10), buffer, nowS)
        assertTrue("same class: oldest P0 makes room", p0.accept)
        assertEquals(listOf("p0a"), p0.evictIds)
        assertNull(store.get("p0a"))
    }

    @Test fun priorityBufferEvictsLowestClassOldestFirst() {
        val buffer = PriorityBuffer(ProtocolConfig(bufferCapacity = 3))
        store.admit(b("p2old", Priority.P2, createdAtMs = nowMs), buffer, nowS)
        store.admit(b("p2new", Priority.P2, createdAtMs = nowMs + 5), buffer, nowS)
        store.admit(b("p1", Priority.P1, createdAtMs = nowMs - 5), buffer, nowS)
        val a = store.admit(b("sos"), buffer, nowS)
        assertTrue(a.accept)
        assertEquals(listOf("p2old"), a.evictIds)
        assertNotNull(store.get("p2new"))
        assertNotNull(store.get("sos"))
    }

    @Test fun duplicateAndDeliveredAreRefusedByAdmit() {
        val buffer = PriorityBuffer(ProtocolConfig())
        assertTrue(store.admit(b("a"), buffer, nowS).accept)
        assertEquals(DropReason.DUPLICATE, store.admit(b("a"), buffer, nowS).dropReason)
        store.markDelivered("z")
        assertEquals(DropReason.DELIVERED, store.admit(b("z"), buffer, nowS).dropReason)
    }

    @Test fun expiredBundlesArePurged() {
        val cfg = ProtocolConfig()
        store.put(b("oldP2", Priority.P2, createdAtMs = nowMs - 3_601_000)) // P2 lifetime 3600 s
        store.put(b("freshP2", Priority.P2))
        val a = store.admit(b("new"), PriorityBuffer(cfg), nowS)
        assertTrue(a.accept)
        assertEquals(listOf("oldP2"), a.expiredIds)
        assertNull(store.get("oldP2"))

        store.put(b("oldP1", Priority.P1, createdAtMs = nowMs - 10_801_000))
        assertEquals(listOf("oldP1"), ForwardingEngine(cfg).purgeExpired(store, nowS))
        assertNotNull(store.get("freshP2"))
    }

    @Test fun engineOriginateAndReceiveThroughTheRoomStore() {
        val engine = ForwardingEngine(ProtocolConfig())
        val a = engine.originate(store, b("sos", origin = "me", copies = 1), nowS)
        assertTrue(a.accept)
        assertEquals(32, store.get("sos")!!.copies) // COPY_BUDGET[P0]
        assertEquals(12, store.get("sos")!!.ttl) // TTL_HOPS[P0]

        val r = engine.receive(store, b("relay").copy(hopCount = 2), 4, nowS)
        assertTrue(r.accept)
        assertEquals(3, store.get("relay")!!.hopCount)
        assertEquals(4, store.get("relay")!!.copies)
    }

}
