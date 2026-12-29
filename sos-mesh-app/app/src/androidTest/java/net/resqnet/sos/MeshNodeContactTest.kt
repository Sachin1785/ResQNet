package net.resqnet.sos

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import kotlinx.coroutines.runBlocking
import net.resqnet.mesh.Bundle
import net.resqnet.mesh.Priority
import net.resqnet.mesh.Protocol
import net.resqnet.mesh.ProtocolConfig
import net.resqnet.sos.data.MeshDatabase
import net.resqnet.sos.data.RoomBundleStore
import net.resqnet.sos.fieldlog.FieldLogger
import net.resqnet.sos.mesh.ContactContext
import net.resqnet.sos.mesh.MeshNode
import net.resqnet.sos.mesh.PeerLink
import net.resqnet.sos.mesh.WriteResult
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File

/**
 * The app's contact sequence (MeshNode, spec 4.2) between two phones without radios: the client side
 * of node A talks to the GATT-server side of node B through a loopback PeerLink that uses the same
 * byte payloads the BLE characteristics carry (HELLO, ACKS, BUNDLE).
 */
@RunWith(AndroidJUnit4::class)
class MeshNodeContactTest {
    private val ctx: Context = ApplicationProvider.getApplicationContext()
    private val dbs = mutableListOf<MeshDatabase>()
    private var nowMs = 1_800_000_000_000L
    private var cfg = ProtocolConfig(protocol = Protocol.RESQNET)

    private class Loopback(private val server: MeshNode, private val clientLabel: String) : PeerLink {
        var writes = 0
        override suspend fun readHello(): ByteArray = server.helloPayload().also { check(it.size <= 512) }
        override suspend fun readAcks(): ByteArray = server.acksPayload().also { check(it.size <= 512) }
        override suspend fun writeBundle(payload: ByteArray): WriteResult {
            writes++
            return if (server.onBundleReceived(payload, clientLabel, -50)) WriteResult.STORED else WriteResult.REFUSED
        }
    }

    private fun node(id: String): MeshNode {
        val db = MeshDatabase.build(ctx, null).also { dbs += it }
        val store = RoomBundleStore(db, selfOrigin = { id }, clockMs = { nowMs })
        val log = FieldLogger(File(ctx.cacheDir, "test-logs"), { id }, { "000000" }, { cfg.protocol }, { 1.0 })
        return MeshNode(store, { cfg }, id, log, peers = null, nodeState = null, clockMs = { nowMs })
    }

    private fun sos(origin: String, id: String = "sos-1", p: Priority = Priority.P0) =
        Bundle(id, p, "2026-12-29T10:00:00Z", 19.07, 72.87, "medical", origin, createdAtMs = nowMs)

    private fun contact(seconds: Int = 5) = ContactContext(
        peerTag = "tag", rssi = -50, neighbourCount = 1, contactSeconds = seconds, deadlineMs = nowMs + 30_000, mtu = 517,
    )

    @Before fun setUp() {
        nowMs = 1_800_000_000_000L
        cfg = ProtocolConfig(protocol = Protocol.RESQNET)
    }

    @After fun tearDown() = dbs.forEach { it.close() }

    @Test fun sprayHandsHalfTheCopiesAndIncrementsHops() = runBlocking {
        val a = node("node-A")
        val b = node("node-B")
        assertTrue(a.originate(sos("node-A"), "test").accept)

        val out = a.runClientContact(Loopback(b, "node-A"), contact(), mutableSetOf())
        assertEquals(null, out.error)
        assertEquals(1, out.sent)
        val atB = b.store.get("sos-1")
        assertNotNull(atB)
        assertEquals(1, atB!!.hopCount)
        assertEquals(16, atB.copies)
        assertEquals(16, a.store.get("sos-1")!!.copies)
    }

    @Test fun sameContactDoesNotResend() = runBlocking {
        val a = node("node-A")
        val b = node("node-B")
        a.originate(sos("node-A"), "test")
        val decided = mutableSetOf<String>()
        val link = Loopback(b, "node-A")
        a.runClientContact(link, contact(), decided)
        val again = a.runClientContact(link, contact(), decided)
        assertEquals(0, again.planned)
        assertEquals(1, link.writes)
    }

    @Test fun deliveredIdsSpreadAndDropTheBundle() = runBlocking {
        val a = node("node-A")
        val b = node("node-B")
        a.originate(sos("node-A"), "test")
        b.store.markDelivered("sos-1") // B heard from a gateway that dispatch has it

        val out = a.runClientContact(Loopback(b, "node-A"), contact(), mutableSetOf())
        assertEquals(1, out.acksMerged)
        assertEquals(0, out.sent)
        assertNull(a.store.get("sos-1"))
        assertTrue(a.store.isDelivered("sos-1"))
    }

    @Test fun gatewayPeerGetsEverythingAndSenderKeepsCopies() = runBlocking {
        val a = node("node-A")
        val gw = node("node-GW").apply {
            online = true
            credentialsSet = true
        }
        a.originate(sos("node-A", id = "bulk", p = Priority.P2), "test")
        // P2 would wait for a 30 s contact with a relay, but a gateway gets it at once (4.3).
        val out = a.runClientContact(Loopback(gw, "node-A"), contact(seconds = 0), mutableSetOf())
        assertEquals(1, out.sent)
        assertTrue(out.peerIsGateway)
        assertNotNull(gw.store.get("bulk"))
        assertEquals(4, a.store.get("bulk")!!.copies) // kept until the server ACK arrives
    }

    @Test fun lowBatteryPeerReceivesNothing() = runBlocking {
        val a = node("node-A")
        val tired = node("node-T").apply { battery = 0.1 }
        a.originate(sos("node-A"), "test")
        val out = a.runClientContact(Loopback(tired, "node-A"), contact(), mutableSetOf())
        assertEquals(0, out.planned)
        assertNull(tired.store.get("sos-1"))
    }

    @Test fun duplicateWriteIsRefusedNotStoredTwice() {
        val b = node("node-B")
        val a = node("node-A")
        a.originate(sos("node-A"), "test")
        val payload = net.resqnet.mesh.Wire.encodeBundleBytes(a.store.get("sos-1")!!)
        assertTrue(b.onBundleReceived(payload, "node-A", -40))
        assertTrue(!b.onBundleReceived(payload, "node-A", -40))
        assertEquals(1, b.store.count())
    }
}
