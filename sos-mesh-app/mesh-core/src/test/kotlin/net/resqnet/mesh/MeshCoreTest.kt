package net.resqnet.mesh

import kotlin.random.Random
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class MeshCoreTest {
    private fun bundle(id: String, p: Priority = Priority.P0, hops: Int = 0, lat: Double = 19.07, lng: Double = 72.87, type: String = "medical") =
        Bundle(id, p, "2026-12-03T10:00:00Z", lat, lng, type, "phone-1", hopCount = hops)

    // Cross-language vectors computed with the backend (auth/devices.py::sign, routes/sos_mesh.py::payload_hash).
    @Test fun payloadHashMatchesBackend() {
        val b = Bundle("m-1", Priority.P0, "2026-12-03T10:00:00Z", 19.07, 72.87, "medical", "x")
        assertEquals("08e54f3b72e30d955a69153c6d0a07366214a2915c80b2fb07e568e8f5631da3", b.payloadHash)
    }

    @Test fun signatureMatchesBackend() {
        assertEquals(
            "827090c520a029a7064048e8feddb7dec3602cc9f410fd34477d065acc8e6d7b",
            GatewaySync.sign("test-secret", 1796376000, "{\"bundles\":[]}".toByteArray()),
        )
    }

    @Test fun storeRejectsDuplicatesAndDropsOnGatewayAck() {
        val s = InMemoryBundleStore()
        assertTrue(s.put(bundle("a")))
        assertFalse(s.put(bundle("a")))
        AckManager(s).onServerAcks(mapOf("a" to ServerAck.STORED))
        assertNull(s.get("a"))
        assertFalse(s.put(bundle("a")), "a delivered bundle must not be re-accepted")
        assertEquals(AckTier.GATEWAY, s.ackTier("a"))
    }

    @Test fun offerHashReconcilesTwoStores() {
        val a = InMemoryBundleStore().apply { (1..200).forEach { put(bundle("m$it")) } }
        val bIds = (100..300).map { "m$it" }
        val missing = missingFor(a, OfferHash.of(bIds)).map { it.msgId }.toSet()
        val truth = (1..99).map { "m$it" }.toSet()
        assertTrue(missing.all { it in truth }, "never offers what the peer has (no false negatives)")
        assertTrue(missing.size >= truth.size * 0.97, "Bloom false positives stay near 1%: ${missing.size}")
        val f = OfferHash.of(bIds)
        val round = OfferHash.fromBytes(f.bits, f.hashes, f.toBytes())
        assertTrue(bIds.all(round::mightContain))
    }

    @Test fun gossipPolicy() {
        val g = GossipEngine(Random(1))
        val sparse = LinkContext(neighbourCount = 1, peerBattery = 1.0, peerIsGateway = false, contactSeconds = 5)
        val dense = sparse.copy(neighbourCount = 30)
        assertEquals(1.0, g.forwardProbability(bundle("a"), sparse))
        assertTrue(g.forwardProbability(bundle("a"), dense) < 0.2)
        assertEquals(0.0, g.forwardProbability(bundle("b", Priority.P2), sparse), "bulk waits for a burst window")
        assertTrue(g.forwardProbability(bundle("b", Priority.P2), sparse.copy(contactSeconds = 40)) > 0)
        assertEquals(0.0, g.forwardProbability(bundle("c", hops = 12), sparse), "TTL")
        assertTrue(g.forwardProbability(bundle("d"), sparse.copy(peerBattery = 0.1)) < g.forwardProbability(bundle("d"), sparse))
        assertEquals(1.0, g.forwardProbability(bundle("e", Priority.P2, hops = 99), sparse.copy(peerIsGateway = true)))
    }

    @Test fun wakeSchedulerNeverSleepsWithP0() {
        assertEquals(10, awakeSeconds(0.1, carryingP0 = true, isGateway = false))
        assertTrue(awakeSeconds(0.1, carryingP0 = false, isGateway = false) < awakeSeconds(1.0, carryingP0 = false, isGateway = false))
    }

    @Test fun gatewaySyncSignsAndParsesAcks() {
        var seen: Map<String, String> = emptyMap()
        var sentBody = ""
        val sync = GatewaySync("http://x/api", "gw-1", "s3cret") { url, headers, body ->
            assertEquals("http://x/api/mesh/sync", url)
            seen = headers
            sentBody = String(body)
            200 to """{"success": true, "acks": [{"msg_id": "a", "status": "stored", "incident_id": 4},
                       {"msg_id": "b\"q", "status": "duplicate", "incident_id": null}, {"msg_id": "c", "status": "rejected", "reason": "x"}]}"""
        }
        val res = sync.sync(listOf(bundle("a"), bundle("b\"q"), bundle("c")), nowSeconds = 1000)
        assertEquals(GatewaySync.sign("s3cret", 1000, sentBody.toByteArray()), seen["X-Signature"])
        assertEquals(mapOf("a" to ServerAck.STORED, "b\\\"q" to ServerAck.DUPLICATE, "c" to ServerAck.REJECTED), res.acks)
        assertTrue(sentBody.contains("\"payload_hash\""))
    }

    @Test fun degradedAllocatorPicksNearestMatchingAgency() {
        val responders = listOf(
            Responder("medic-far", 2, 19.20, 72.87),
            Responder("police-near", 0, 19.071, 72.871),
            Responder("medic-near", 2, 19.08, 72.87),
        )
        val s = DegradedAllocator.suggest(listOf(bundle("a", type = "medical"), bundle("b", type = "medical")), responders)
        assertEquals(listOf("medic-near", "medic-far"), s.map { it.responderId })
        assertTrue(s.all { it.decisionLayer == "degraded" })
    }
}
