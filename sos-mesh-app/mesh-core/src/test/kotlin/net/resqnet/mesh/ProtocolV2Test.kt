package net.resqnet.mesh

import kotlin.random.Random
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** Random whose nextDouble() is fixed: 0.0 = every probability draw succeeds, 0.999 = only p = 1 succeeds. */
private class FixedRandom(private val v: Double) : Random() {
    override fun nextBits(bitCount: Int): Int = 0
    override fun nextDouble(): Double = v
}

private const val NOW = 1_800_000_000L

private fun b(
    id: String,
    p: Priority = Priority.P0,
    hops: Int = 0,
    copies: Int = p.copyBudget,
    createdAt: Long = NOW,
    origin: String = "other",
    ttl: Int = p.ttlHops,
) = Bundle(id, p, "2026-12-03T10:00:00Z", 19.07, 72.87, "medical", origin, hopCount = hops, ttl = ttl, createdAtMs = createdAt * 1000, copies = copies)

private fun hello(
    id: String,
    battery: Double = 1.0,
    gw: Boolean = false,
    low: Boolean = false,
    score: Double = 0.0,
    offer: Collection<String> = emptyList(),
    delivered: List<String> = emptyList(),
    protocol: Protocol = Protocol.RESQNET,
) = Hello(id, battery, gw, low, score, OfferHash.of(offer), delivered, protocol)

private fun store(vararg bs: Bundle) = InMemoryBundleStore().apply { bs.forEach { assertTrue(put(it)) } }

private fun List<Transfer>.ids() = map { it.bundle.msgId }

class GatewayScoreTest {
    @Test fun boostAgingAndTransitivityMatchHandComputedValues() {
        val s = GatewayScore(ProtocolConfig(), { false })
        assertEquals(0.0, s.value(0), 1e-12)
        s.onContact(peerIsGateway = true, peerScore = 1.0, nowSeconds = 0)
        assertEquals(0.75, s.value(0), 1e-12) // 0 + (1 - 0) * 0.75
        assertEquals(0.735, s.value(30), 1e-12) // 0.75 * 0.98
        assertEquals(0.7203, s.value(60), 1e-12) // 0.75 * 0.98^2
        s.onContact(peerIsGateway = false, peerScore = 0.5, nowSeconds = 60)
        assertEquals(0.7552625, s.value(60), 1e-12) // 0.7203 + 0.2797 * 0.5 * 0.25
        s.onContact(peerIsGateway = true, peerScore = 1.0, nowSeconds = 60)
        assertEquals(0.938815625, s.value(60), 1e-12) // 0.7552625 + 0.2447375 * 0.75
    }

    @Test fun fractionalAgingUsesRealExponent() {
        val s = GatewayScore(ProtocolConfig(), { false }, initialValue = 0.8, initialTimeSeconds = 0)
        assertEquals(0.8 * 0.98994949366116653, s.value(15), 1e-12) // 0.8 * 0.98^0.5
    }

    @Test fun transitivityNeverLowersTheScore() {
        val s = GatewayScore(ProtocolConfig(), { false }, initialValue = 0.5, initialTimeSeconds = 0)
        s.onContact(peerIsGateway = false, peerScore = 0.0, nowSeconds = 0)
        assertEquals(0.5, s.value(0), 1e-12)
    }

    @Test fun gatewayIsOneAndAgesFromOneAfterwards() {
        var gw = true
        val s = GatewayScore(ProtocolConfig(), { gw })
        assertEquals(1.0, s.value(90))
        s.onContact(peerIsGateway = false, peerScore = 0.0, nowSeconds = 90)
        assertEquals(1.0, s.value(90))
        gw = false
        assertEquals(0.98, s.value(120), 1e-12)
    }

    @Test fun switchedOffScoreIsNotTracked() {
        val s = GatewayScore(ProtocolConfig(gatewayScoreOn = false), { false })
        s.onContact(peerIsGateway = true, peerScore = 1.0, nowSeconds = 0)
        assertEquals(0.0, s.value(0))
        assertEquals(1.0, GatewayScore(ProtocolConfig(gatewayScoreOn = false), { true }).value(0))
    }
}

class ForwardingEngineTest {
    private val always = FixedRandom(0.0)
    private val never = FixedRandom(0.999)

    @Test fun sprayHalvesTheBudget() {
        val e = ForwardingEngine(ProtocolConfig(), always)
        val st = store(b("a", copies = 32), b("b", copies = 5))
        val plan = e.plan(hello("me"), hello("peer"), st, neighbourCount = 1, contactSeconds = 60, nowSeconds = NOW)
        assertEquals(listOf("a", "b"), plan.ids())
        assertEquals(16, plan[0].copiesGiven)
        assertEquals(16, plan[0].copiesKept)
        assertEquals(2, plan[1].copiesGiven) // floor(5 / 2)
        assertEquals(3, plan[1].copiesKept) // ceil(5 / 2)
        assertTrue(plan.none { it.dropLocalAfter || it.toGateway })
        assertEquals(16, plan[0].outgoing.copies)
        plan.forEach { e.onSent(st, it) }
        assertEquals(16, st.get("a")!!.copies)
        assertEquals(3, st.get("b")!!.copies)

        val rx = InMemoryBundleStore()
        assertTrue(e.onReceived(rx, plan[0].outgoing, plan[0].copiesGiven, NOW))
        assertEquals(1, rx.get("a")!!.hopCount, "receiver increments the hop count")
        assertEquals(16, rx.get("a")!!.copies)
        assertFalse(e.onReceived(rx, plan[0].outgoing, 16, NOW), "duplicate")
    }

    @Test fun sprayIsProbabilistic() {
        val e = ForwardingEngine(ProtocolConfig(), never)
        val st = store(b("p0"), b("p1", Priority.P1))
        // P0 at full peer battery has p = 1 and always goes; P1 has p = 0.6 and fails a draw of 0.999.
        assertEquals(listOf("p0"), e.plan(hello("me"), hello("peer"), st, 1, 60, NOW).ids())
        assertEquals(0.39, e.forwardProbability(b("x", Priority.P1), hello("p", battery = 0.5), 1), 1e-12) // 0.6 * (0.3 + 0.35)
    }

    @Test fun focusHandsCustodyOnlyToABetterPeer() {
        val e = ForwardingEngine(ProtocolConfig(), always)
        val st = store(b("f", copies = 1))
        assertTrue(e.plan(hello("me", score = 0.5), hello("p", score = 0.59), st, 1, 60, NOW).isEmpty())
        val t = e.plan(hello("me", score = 0.5), hello("p", score = 0.6), st, 1, 60, NOW).single()
        assertTrue(t.dropLocalAfter)
        assertEquals(1, t.copiesGiven)
        e.onSent(st, t)
        assertNull(st.get("f"), "custody moved")
    }

    @Test fun lowBatteryRules() {
        val e = ForwardingEngine(ProtocolConfig(), always)
        val st = store(b("own", origin = "me"), b("relay", origin = "x"))
        val meLow = hello("me", battery = 0.1, low = true)
        val peerLow = hello("p", battery = 0.1, low = true)
        assertEquals(listOf("own"), e.plan(meLow, hello("p"), st, 1, 60, NOW).ids(), "LOW_BATTERY sender sends only its own bundles")
        assertTrue(e.plan(hello("me"), peerLow, st, 1, 60, NOW).isEmpty(), "LOW_BATTERY peer gets nothing")
        assertTrue(e.plan(meLow, peerLow, st, 1, 60, NOW).isEmpty())
        assertEquals(listOf("own", "relay"), e.plan(meLow, hello("gw", gw = true, score = 1.0), st, 1, 60, NOW).ids())

        val cfg = ProtocolConfig()
        assertTrue(cfg.isLowBattery(0.19, isGateway = false))
        assertFalse(cfg.isLowBattery(0.20, isGateway = false))
        assertFalse(cfg.isLowBattery(0.05, isGateway = true))
        assertTrue(e.hello("me", 0.1, false, 0.3, st).lowBattery)
        assertFalse(e.hello("me", 0.1, true, 0.3, st).lowBattery)
    }

    @Test fun gatewayPeerReceivesEverythingItLacks() {
        val e = ForwardingEngine(ProtocolConfig(), never)
        val st = store(
            b("focus", copies = 1),
            b("ttl", hops = 12),
            b("p1", Priority.P1),
            b("p2", Priority.P2),
            b("old", Priority.P2, createdAt = NOW - 4000), // past LIFETIME_S
            b("known"),
            b("dlv"),
        )
        val gw = hello("gw", gw = true, score = 1.0, offer = listOf("known"), delivered = listOf("dlv"))
        val plan = e.plan(hello("me", battery = 0.1, low = true), gw, st, neighbourCount = 50, contactSeconds = 1, nowSeconds = NOW)
        assertEquals(listOf("focus", "ttl", "p1", "p2"), plan.ids())
        assertTrue(plan.all { it.toGateway && !it.dropLocalAfter && it.copiesKept == it.bundle.copies })
        plan.forEach { e.onSent(st, it) }
        assertEquals(1, st.get("focus")!!.copies, "sender keeps its copies until the ACK")
        assertEquals(Priority.P1.copyBudget, st.get("p1")!!.copies)
    }

    @Test fun orderIsPriorityThenOldest() {
        val e = ForwardingEngine(ProtocolConfig(), always)
        val st = store(b("p1-new", Priority.P1, createdAt = NOW - 1), b("p0-new", createdAt = NOW - 5), b("p0-old", createdAt = NOW - 50), b("p1-old", Priority.P1, createdAt = NOW - 100))
        assertEquals(listOf("p0-old", "p0-new", "p1-old", "p1-new"), e.plan(hello("me"), hello("p"), st, 1, 60, NOW).ids())
    }

    @Test fun lifetimeAndTtl() {
        val cfg = ProtocolConfig()
        assertFalse(cfg.isExpired(b("x", Priority.P2), NOW + 3599))
        assertTrue(cfg.isExpired(b("x", Priority.P2), NOW + 3600))
        assertFalse(cfg.isExpired(b("x", Priority.P1), NOW + 10799))
        assertTrue(cfg.isExpired(b("x", Priority.P1), NOW + 10800))
        assertTrue(cfg.isExpired(b("x", Priority.P0), NOW + 21600))

        val e = ForwardingEngine(cfg, always)
        val st = store(b("hop12", hops = 12), b("hop11", hops = 11), b("p1hop6", Priority.P1, hops = 6), b("p1hop5", Priority.P1, hops = 5))
        assertEquals(listOf("hop11", "p1hop5"), e.plan(hello("me"), hello("p"), st, 1, 60, NOW).ids())

        val st2 = store(b("p2", Priority.P2), b("p0"))
        assertEquals(listOf("p2"), e.purgeExpired(st2, NOW + 3600))
        assertNotNull(st2.get("p0"))
        assertFalse(e.onReceived(InMemoryBundleStore(), b("late", Priority.P2), 1, NOW + 3600), "expired bundles are refused")
        assertEquals(DropReason.EXPIRED, e.receive(InMemoryBundleStore(), b("late", Priority.P2), 1, NOW + 3600).dropReason)
    }

    @Test fun p2NeedsABurstContact() {
        val e = ForwardingEngine(ProtocolConfig(), always)
        val st = store(b("bulk", Priority.P2))
        assertTrue(e.plan(hello("me"), hello("p"), st, 1, contactSeconds = 29, nowSeconds = NOW).isEmpty())
        assertEquals(listOf("bulk"), e.plan(hello("me"), hello("p"), st, 1, contactSeconds = 30, nowSeconds = NOW).ids())
    }

    @Test fun replanningInOneContactSendsAndDrawsOnce() {
        val e = ForwardingEngine(ProtocolConfig(), never)
        val st = store(b("p0"), b("p1", Priority.P1), b("bulk", Priority.P2))
        val decided = HashSet<String>()
        assertEquals(listOf("p0"), e.plan(hello("me"), hello("p"), st, 1, 10, NOW, decided).ids())
        assertEquals(setOf("p0", "p1"), decided, "p1 failed its draw; bulk was not drawn yet (burst rule)")
        val always = ForwardingEngine(ProtocolConfig(), FixedRandom(0.0))
        assertEquals(listOf("bulk"), always.plan(hello("me"), hello("p"), st, 1, 40, NOW, decided).ids())
        assertTrue(always.plan(hello("me"), hello("p"), st, 1, 50, NOW, decided).isEmpty())
    }

    @Test fun neverSendsWhatThePeerHasOrWhatIsDelivered() {
        val e = ForwardingEngine(ProtocolConfig(), always)
        val st = store(b("has"), b("dlv"), b("new"))
        st.markAcked("dlv-local", AckTier.GATEWAY)
        assertEquals(listOf("new"), e.plan(hello("me"), hello("p", offer = listOf("has"), delivered = listOf("dlv")), st, 1, 60, NOW).ids())
    }

    @Test fun originAppliesTtlAndCopyBudget() {
        val e = ForwardingEngine(ProtocolConfig(), always)
        val st = InMemoryBundleStore()
        assertTrue(e.originate(st, b("x", Priority.P1, hops = 3, copies = 99, ttl = 1), NOW).accept)
        val x = st.get("x")!!
        assertEquals(0, x.hopCount)
        assertEquals(6, x.ttl)
        assertEquals(8, x.copies)
    }
}

class AblationTest {
    private val always = FixedRandom(0.0)
    private val never = FixedRandom(0.999)

    @Test fun prioritiesOffUsesP0Parameters() {
        val on = ForwardingEngine(ProtocolConfig(), always).prepareOrigin(b("x", Priority.P2))
        assertEquals(3, on.ttl)
        assertEquals(4, on.copies)
        val cfg = ProtocolConfig(priorities = false)
        val off = ForwardingEngine(cfg, always).prepareOrigin(b("x", Priority.P2))
        assertEquals(12, off.ttl)
        assertEquals(32, off.copies)
        assertEquals(1.0, cfg.baseProbability(Priority.P2))
        assertEquals(21600L, cfg.lifetimeFor(Priority.P2))
        assertFalse(cfg.isExpired(b("x", Priority.P2), NOW + 3600))
        // a P2 relayed at hop 5 (wire ttl 3) still moves: the TTL is P0's
        val st = store(b("p2", Priority.P2, hops = 5))
        assertEquals(listOf("p2"), ForwardingEngine(cfg, always).plan(hello("me"), hello("p"), st, 1, 60, NOW).ids())
    }

    @Test fun copyBudgetOffMeansProbabilityOnly() {
        val e = ForwardingEngine(ProtocolConfig(copyBudgetOn = false), always)
        val st = store(b("c", copies = 1))
        val t = e.plan(hello("me", score = 0.5), hello("p", score = 0.0), st, 1, 60, NOW).single()
        assertFalse(t.dropLocalAfter)
        e.onSent(st, t)
        assertEquals(1, st.get("c")!!.copies)
        val stP1 = store(b("p1", Priority.P1, copies = 8))
        assertTrue(ForwardingEngine(ProtocolConfig(copyBudgetOn = false), never).plan(hello("me"), hello("p"), stP1, 1, 60, NOW).isEmpty())
    }

    @Test fun gatewayScoreOffWaitsForAGateway() {
        val st = store(b("f", copies = 1))
        assertEquals(1, ForwardingEngine(ProtocolConfig(), always).plan(hello("me", score = 0.0), hello("p", score = 0.9), st, 1, 60, NOW).size)
        val off = ForwardingEngine(ProtocolConfig(gatewayScoreOn = false), always)
        assertTrue(off.plan(hello("me", score = 0.0), hello("p", score = 0.9), st, 1, 60, NOW).isEmpty())
        assertEquals(1, off.plan(hello("me"), hello("gw", gw = true, score = 1.0), st, 1, 60, NOW).size)
    }

    @Test fun priorityBufferOffEvictsOldest() {
        val stale = listOf(b("a", createdAt = NOW - 30), b("b", Priority.P2, createdAt = NOW - 20), b("c", Priority.P2, createdAt = NOW - 10))
        val incoming = b("d", Priority.P2)
        assertEquals(listOf("b"), PriorityBuffer(ProtocolConfig(bufferCapacity = 3)).admit(stale, incoming, NOW).evictIds)
        val off = PriorityBuffer(ProtocolConfig(bufferCapacity = 3, priorityBuffer = false)).admit(stale, incoming, NOW)
        assertTrue(off.accept)
        assertEquals(listOf("a"), off.evictIds, "oldest regardless of priority")
    }

    @Test fun batteryRolesOffIgnoresLowBattery() {
        val e = ForwardingEngine(ProtocolConfig(batteryRoles = false), always)
        val st = store(b("own", origin = "me"), b("relay", origin = "x"))
        assertEquals(listOf("own", "relay"), e.plan(hello("me", battery = 0.1, low = true), hello("p", battery = 0.1, low = true), st, 1, 60, NOW).ids())
        assertFalse(ProtocolConfig(batteryRoles = false).isLowBattery(0.05, isGateway = false))
    }

    @Test fun adaptiveDensityOffFixesFactorAtOne() {
        val peer = hello("p")
        val on = ForwardingEngine(ProtocolConfig(), always)
        val off = ForwardingEngine(ProtocolConfig(adaptiveDensity = false), always)
        assertEquals(0.3, on.forwardProbability(b("x", Priority.P1), peer, 6), 1e-12) // 0.6 * 3/6
        assertEquals(0.6, on.forwardProbability(b("x", Priority.P1), peer, 2), 1e-12)
        assertEquals(0.6, off.forwardProbability(b("x", Priority.P1), peer, 6), 1e-12)
        assertEquals(1.0, on.forwardProbability(b("x", Priority.P0), peer, 30), 1e-12, "P0 is exempt")
    }

    @Test fun dutyCycle() {
        val cfg = ProtocolConfig()
        assertEquals(3, WakeSchedule.awakeSeconds(cfg, 1.0, carryingP0 = false, isGateway = false)) // floor(10 * 0.3 * 1.0)
        assertEquals(1, WakeSchedule.awakeSeconds(cfg, 0.0, carryingP0 = false, isGateway = false)) // max(1, floor(1.5))
        assertEquals(2, WakeSchedule.awakeSeconds(cfg, 0.5, carryingP0 = false, isGateway = false)) // floor(2.25)
        assertEquals(10, WakeSchedule.awakeSeconds(cfg, 0.1, carryingP0 = true, isGateway = false))
        assertEquals(10, WakeSchedule.awakeSeconds(cfg, 0.1, carryingP0 = false, isGateway = true))
        assertEquals(10, WakeSchedule.awakeSeconds(ProtocolConfig(dutyCycleOn = false), 0.1, carryingP0 = false, isGateway = false))
        assertTrue(WakeSchedule.isAwake(cfg, 1.0, false, false, nowSeconds = 1002))
        assertFalse(WakeSchedule.isAwake(cfg, 1.0, false, false, nowSeconds = 1003))
        assertEquals(5L, WakeSchedule.secondsUntilAwake(cfg, 1.0, false, false, nowSeconds = 1005))
        assertTrue(WakeSchedule.isAwake(ProtocolConfig(dutyCycleOn = false), 1.0, false, false, nowSeconds = 1005))
    }

    @Test fun acksSwitch() {
        val on = ForwardingEngine(ProtocolConfig(), always)
        val st = store(b("a"), b("b"))
        assertEquals(listOf("a"), on.mergeAcks(st, hello("p", delivered = listOf("a", "zz"))))
        assertNull(st.get("a"))
        assertTrue(st.isDelivered("zz"))
        assertEquals(listOf("zz", "a"), on.hello("me", 1.0, false, 0.0, st).recentDelivered)
        assertEquals(listOf("zz", "a"), on.acksPayload(st))

        val off = ForwardingEngine(ProtocolConfig(acks = false), always)
        val st2 = store(b("a"), b("b"))
        assertTrue(off.mergeAcks(st2, hello("p", delivered = listOf("a"))).isEmpty())
        assertNotNull(st2.get("a"), "without ACKs bundles live until their lifetime")
        st2.markDelivered("b")
        assertTrue(off.hello("me", 1.0, false, 0.0, st2).recentDelivered.isEmpty())
        assertEquals(listOf("a"), off.plan(hello("me"), hello("p", delivered = listOf("a")), st2, 1, 60, NOW).ids())
    }
}

class PriorityBufferTest {
    private val buf = PriorityBuffer(ProtocolConfig(bufferCapacity = 3))
    private fun p0s() = listOf(b("a", createdAt = NOW - 3), b("b", createdAt = NOW - 2), b("c", createdAt = NOW - 1))

    @Test fun neverEvictsP0ForLowerClasses() {
        for (p in listOf(Priority.P1, Priority.P2)) {
            val a = buf.admit(p0s(), b("in", p), NOW)
            assertFalse(a.accept)
            assertEquals(DropReason.REJECTED_FULL, a.dropReason)
            assertTrue(a.evictIds.isEmpty())
        }
        val st = InMemoryBundleStore().apply { p0s().forEach { put(it) } }
        repeat(20) { i -> assertFalse(st.admit(b("low$i", if (i % 2 == 0) Priority.P1 else Priority.P2), buf, NOW).accept) }
        assertEquals(setOf("a", "b", "c"), st.ids())
    }

    @Test fun samePriorityEvictsOldest() {
        val a = buf.admit(p0s(), b("in"), NOW)
        assertTrue(a.accept)
        assertEquals(listOf("a"), a.evictIds)
        val st = InMemoryBundleStore().apply { p0s().forEach { put(it) } }
        assertTrue(st.admit(b("in"), buf, NOW).accept)
        assertEquals(setOf("b", "c", "in"), st.ids())
    }

    @Test fun evictsOldestOfLowestClass() {
        val cur = listOf(b("x", createdAt = NOW - 50), b("y", Priority.P1, createdAt = NOW - 5), b("z", Priority.P1, createdAt = NOW - 20))
        assertEquals(listOf("z"), buf.admit(cur, b("in"), NOW).evictIds)
        assertFalse(buf.admit(cur, b("in", Priority.P2), NOW).accept, "lowest present class (P1) outranks an incoming P2")

        val four = PriorityBuffer(ProtocolConfig(bufferCapacity = 4))
        val cur4 = listOf(b("x"), b("y", Priority.P1), b("q", Priority.P2, createdAt = NOW - 1), b("r", Priority.P2, createdAt = NOW - 9))
        assertEquals(listOf("r"), four.admit(cur4, b("in", Priority.P1), NOW).evictIds)
    }

    @Test fun expiredArePurgedBeforeTheCheck() {
        val cur = listOf(b("old", Priority.P2, createdAt = NOW - 3600), b("x"), b("y"))
        val a = buf.admit(cur, b("in", Priority.P1), NOW)
        assertTrue(a.accept)
        assertTrue(a.evictIds.isEmpty())
        assertEquals(listOf("old"), a.expiredIds)
        val st = InMemoryBundleStore().apply { cur.forEach { put(it) } }
        assertTrue(st.admit(b("in", Priority.P1), buf, NOW).accept)
        assertEquals(setOf("x", "y", "in"), st.ids())
    }

    @Test fun variantsUseThePlainBuffer() {
        val cur = listOf(b("a", createdAt = NOW - 30), b("b", Priority.P2, createdAt = NOW - 20), b("c", Priority.P2, createdAt = NOW - 10))
        val a = PriorityBuffer(ProtocolConfig(protocol = Protocol.EPIDEMIC, bufferCapacity = 3)).admit(cur, b("d", Priority.P2), NOW)
        assertEquals(listOf("a"), a.evictIds)
    }

    @Test fun storeRefusesDuplicatesAndDelivered() {
        val st = InMemoryBundleStore()
        assertTrue(st.admit(b("a"), buf, NOW).accept)
        assertEquals(DropReason.DUPLICATE, st.admit(b("a"), buf, NOW).dropReason)
        st.markDelivered("a")
        assertEquals(DropReason.DELIVERED, st.admit(b("a"), buf, NOW).dropReason)
    }

    @Test fun deliveredCacheIsBoundedLru() {
        val st = InMemoryBundleStore(ackCacheSize = 3)
        listOf("a", "b", "c", "d").forEach { st.markDelivered(it) }
        assertFalse(st.isDelivered("a"), "oldest evicted")
        assertEquals(listOf("d", "c", "b"), st.recentDelivered(10))
        assertEquals(listOf("d"), st.recentDelivered(1))
        assertTrue(st.put(b("a")), "an id that fell out of the cache can be stored again")
        assertTrue(st.update(b("a", copies = 7)))
        assertEquals(7, st.get("a")!!.copies)
        assertFalse(st.update(b("nope")))
    }
}

class VariantTest {
    private val never = FixedRandom(0.999)

    @Test fun epidemicSendsEverythingThePeerLacksWithinTtl() {
        val e = ForwardingEngine(ProtocolConfig(protocol = Protocol.EPIDEMIC), never)
        val st = store(b("one", copies = 1), b("ttl", hops = 12), b("p1", Priority.P1), b("p2", Priority.P2), b("has"))
        val plan = e.plan(hello("me", low = true), hello("p", battery = 0.1, low = true, offer = listOf("has")), st, 50, contactSeconds = 1, nowSeconds = NOW)
        assertEquals(listOf("one", "p1", "p2"), plan.ids())
        assertTrue(plan.none { it.dropLocalAfter })
        plan.forEach { e.onSent(st, it) }
        assertEquals(1, st.get("one")!!.copies)
        assertEquals(Priority.P1.copyBudget, st.get("p1")!!.copies)
    }

    @Test fun floodHopUsesTtlFive() {
        val e = ForwardingEngine(ProtocolConfig(protocol = Protocol.FLOOD_HOP), never)
        assertEquals(5, e.prepareOrigin(b("x")).ttl)
        assertEquals(5, e.prepareOrigin(b("x", Priority.P2)).ttl)
        val st = store(b("hop5", hops = 5), b("hop4", hops = 4), b("p2hop4", Priority.P2, hops = 4))
        assertEquals(listOf("hop4", "p2hop4"), e.plan(hello("me"), hello("p"), st, 1, 1, NOW).ids())
    }

    @Test fun sprayAndWait() {
        val e = ForwardingEngine(ProtocolConfig(protocol = Protocol.SPRAY_WAIT), never)
        assertEquals(8, e.prepareOrigin(b("x")).copies)
        assertEquals(8, e.prepareOrigin(b("x", Priority.P2)).copies)
        val st = store(b("eight", copies = 8), b("three", copies = 3), b("one", copies = 1))
        val plan = e.plan(hello("me", score = 0.0), hello("p", score = 1.0), st, 1, 1, NOW)
        assertEquals(listOf("eight", "three"), plan.ids())
        assertEquals(4, plan[0].copiesGiven)
        assertEquals(1, plan[1].copiesGiven)
        assertEquals(2, plan[1].copiesKept)
        plan.forEach { e.onSent(st, it) }
        assertEquals(4, st.get("eight")!!.copies)
        assertEquals(2, st.get("three")!!.copies)
        val toGw = e.plan(hello("me"), hello("gw", gw = true, score = 1.0), st, 1, 1, NOW)
        assertEquals(listOf("eight", "one", "three"), toGw.ids(), "wait phase: direct delivery to a gateway")
    }
}
