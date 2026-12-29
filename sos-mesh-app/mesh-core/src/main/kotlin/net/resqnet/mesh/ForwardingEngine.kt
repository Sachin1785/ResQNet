package net.resqnet.mesh

import kotlin.math.max
import kotlin.math.min
import kotlin.random.Random

/**
 * One bundle selected for a peer.
 *
 * @property bundle the bundle as stored on the sender at planning time.
 * @property copiesGiven copy budget handed to the receiver; it goes on the wire as `copies` (see [outgoing]).
 * @property dropLocalAfter custody moves (focus phase, 4.4): the sender deletes its copy after a successful send.
 * @property copiesKept copies the sender keeps (extension of section 8). [ForwardingEngine.onSent] subtracts
 *   `bundle.copies - copiesKept` from the stored value.
 * @property toGateway the peer is a gateway (delivery transfer; the sender keeps its copies until the ACK).
 */
data class Transfer(
    val bundle: Bundle,
    val copiesGiven: Int,
    val dropLocalAfter: Boolean,
    val copiesKept: Int = bundle.copies,
    val toGateway: Boolean = false,
) {
    /** The bundle to put on the wire: same fields, `copies = copiesGiven`. Hop count is incremented by the receiver. */
    val outgoing: Bundle get() = bundle.copy(copies = copiesGiven)
}

/**
 * Forwarding rules of SOS_MESH_PROTOCOL_V2 (4.2 to 4.6) and the field-trial variants of section 6.
 * Stateless apart from [random] (the only source of randomness); all node state lives in the
 * [BundleStore] and in [GatewayScore].
 *
 * One contact, per direction (see README "Driving a contact"):
 * ```
 * purgeExpired(store, now)
 * val mine = hello(nodeId, battery, isGateway, score.value(now), store)    // send it; receive peer's
 * mergeAcks(store, peer)                                                   // 4.2 step 2
 * score.onContact(peer.isGateway, peer.gwScore, now)                       // 4.2 step 3
 * val plan = plan(mine.copy(gwScore = score.value(now)), peer, store, neighbours, contactSeconds, now)
 * for (t in plan) if (send(Wire.encodeBundle(t.outgoing))) onSent(store, t) // stop when the link drops
 * // receiver: onReceived(store, decoded, decoded.copies, now)
 * ```
 */
class ForwardingEngine(val cfg: ProtocolConfig, private val random: Random = Random.Default) {
    /** The section 4.6 buffer configured from [cfg]; pass it to [BundleStore.admit]. */
    val buffer: PriorityBuffer = PriorityBuffer(cfg)

    // ---------------------------------------------------------------- contact set-up

    /** Build this node's Hello: role from [ProtocolConfig.isLowBattery], offer over the live ids, recent delivered ids (empty when `acks` is off). */
    fun hello(nodeId: String, battery: Double, isGateway: Boolean, gwScore: Double, store: BundleStore): Hello = Hello(
        nodeId = nodeId,
        battery = battery.coerceIn(0.0, 1.0),
        isGateway = isGateway,
        lowBattery = cfg.isLowBattery(battery, isGateway),
        gwScore = if (isGateway) 1.0 else gwScore.coerceIn(0.0, 1.0),
        offer = OfferHash.of(store.ids()),
        recentDelivered = if (cfg.acks) store.recentDelivered(cfg.helloDeliveredMax) else emptyList(),
        protocol = cfg.protocol,
    )

    /** Ids to serve on the ACKS characteristic (up to 256 most recent; empty when `acks` is off). */
    fun acksPayload(store: BundleStore): List<String> =
        if (cfg.acks) store.recentDelivered(cfg.acksCharacteristicMax) else emptyList()

    /** 4.2 step 2 with the peer's Hello. Returns the ids whose bundles were dropped from [store]. */
    fun mergeAcks(store: BundleStore, peer: Hello): List<String> = mergeAcks(store, peer.recentDelivered)

    /**
     * ACK merge: add [deliveredIds] to the delivered set and drop those bundles. No-op when `acks` is off.
     * Returns the ids whose bundles were dropped (for the `ack_merged` log event).
     */
    fun mergeAcks(store: BundleStore, deliveredIds: Collection<String>): List<String> {
        if (!cfg.acks) return emptyList()
        val dropped = ArrayList<String>()
        for (id in deliveredIds) {
            if (store.get(id) != null) dropped += id
            if (!store.isDelivered(id)) store.markDelivered(id)
        }
        return dropped
    }

    /** Remove bundles past LIFETIME_S; returns their ids (log them as `expired`). */
    fun purgeExpired(store: BundleStore, nowSeconds: Long): List<String> =
        store.purgeExpired { cfg.isExpired(it, nowSeconds) }

    /** True if the store holds a P0 (wake schedule 4.7). */
    fun carryingP0(store: BundleStore): Boolean = store.all().any { it.priority == Priority.P0 }

    // ---------------------------------------------------------------- origin

    /** A new bundle as the configured protocol wants it: hop 0, `ttl` and `copies` from [cfg]. */
    fun prepareOrigin(b: Bundle): Bundle =
        b.copy(hopCount = 0, ttl = cfg.ttlFor(b.priority), copies = cfg.initialCopies(b.priority))

    /** Store a bundle created on this phone (through the 4.6 buffer). */
    fun originate(store: BundleStore, b: Bundle, nowSeconds: Long): Admission =
        store.admit(prepareOrigin(b), buffer, nowSeconds)

    // ---------------------------------------------------------------- sender

    /** Spray-phase forwarding probability of 4.5 towards [peer]. */
    fun forwardProbability(b: Bundle, peer: Hello, neighbourCount: Int): Double {
        var p = cfg.baseProbability(b.priority)
        if (cfg.adaptiveDensity && b.priority != Priority.P0) {
            p *= min(1.0, cfg.densityKnee.toDouble() / max(1, neighbourCount).toDouble())
        }
        p *= 0.3 + 0.7 * peer.battery.coerceIn(0.0, 1.0)
        return p
    }

    /**
     * Sender rules 4.3-4.5 (or the section 6 variant) for one contact: what to send to this peer, in
     * order (highest priority first, then oldest `createdAtMs`). Does not modify [store].
     *
     * [self] should carry this node's score AFTER the 4.1 update of this contact (4.2 step 3 runs before
     * step 4); [peer] is the Hello as received. Draws one random number per bundle that reaches the
     * probability rule.
     *
     * [decided] (extension of section 8) supports re-planning during one long contact (P2 becomes eligible
     * after `BURST_CONTACT_S`): pass the same mutable set to every call of the contact. Bundles in it are
     * skipped; every bundle that is planned, or that fails its probability draw, is added, so each bundle is
     * sent at most once and drawn at most once per contact (4.5).
     */
    fun plan(
        self: Hello,
        peer: Hello,
        store: BundleStore,
        neighbourCount: Int,
        contactSeconds: Int,
        nowSeconds: Long,
        decided: MutableSet<String>? = null,
    ): List<Transfer> {
        val transfers = planInternal(self, peer, store, neighbourCount, contactSeconds, nowSeconds, decided)
        decided?.addAll(transfers.map { it.bundle.msgId })
        return transfers
    }

    private fun planInternal(
        self: Hello,
        peer: Hello,
        store: BundleStore,
        neighbourCount: Int,
        contactSeconds: Int,
        nowSeconds: Long,
        decided: MutableSet<String>?,
    ): List<Transfer> {
        val peerDelivered: Set<String> = if (cfg.acks) peer.recentDelivered.toHashSet() else emptySet()
        val candidates = store.all()
            .filter { b ->
                (decided == null || b.msgId !in decided) &&
                    !peer.offer.mightContain(b.msgId) &&
                    b.msgId !in peerDelivered &&
                    !store.isDelivered(b.msgId) &&
                    !cfg.isExpired(b, nowSeconds)
            }
            .sortedWith(TRANSFER_ORDER)

        // 4.3 first rule, shared by every protocol: a gateway gets everything it lacks (delivery).
        if (peer.isGateway) return candidates.map { Transfer(it, 1, dropLocalAfter = false, copiesKept = it.copies, toGateway = true) }

        return when (cfg.protocol) {
            Protocol.RESQNET -> planResqnet(self, peer, candidates, neighbourCount, contactSeconds, decided)
            Protocol.EPIDEMIC, Protocol.FLOOD_HOP -> candidates
                .filter { it.hopCount < cfg.effectiveTtl(it) }
                .map { Transfer(it, it.copies, dropLocalAfter = false, copiesKept = it.copies) }
            Protocol.SPRAY_WAIT -> candidates
                .filter { it.hopCount < cfg.effectiveTtl(it) && it.copies > 1 }
                .map { val give = it.copies / 2; Transfer(it, give, dropLocalAfter = false, copiesKept = it.copies - give) }
        }
    }

    private fun planResqnet(
        self: Hello,
        peer: Hello,
        candidates: List<Bundle>,
        neighbourCount: Int,
        contactSeconds: Int,
        decided: MutableSet<String>?,
    ): List<Transfer> {
        val peerLow = cfg.batteryRolesActive && peer.lowBattery && !peer.isGateway
        if (peerLow) return emptyList() // it must not spend energy relaying
        val selfLow = cfg.batteryRolesActive && self.lowBattery && !self.isGateway
        val out = ArrayList<Transfer>()
        for (b in candidates) {
            if (selfLow && b.originDeviceId != self.nodeId) continue
            if (b.hopCount >= cfg.effectiveTtl(b)) continue
            if (b.priority == Priority.P2 && contactSeconds < cfg.burstContactSeconds) continue

            if (!cfg.copyBudgetOn) { // unlimited copies: probability rule only
                if (random.nextDouble() < forwardProbability(b, peer, neighbourCount)) {
                    out += Transfer(b, b.copies, dropLocalAfter = false, copiesKept = b.copies)
                } else {
                    decided?.add(b.msgId)
                }
                continue
            }
            val copies = max(1, b.copies)
            if (copies > 1) { // spray
                if (random.nextDouble() < forwardProbability(b, peer, neighbourCount)) {
                    val give = copies / 2
                    out += Transfer(b, give, dropLocalAfter = false, copiesKept = copies - give)
                } else {
                    decided?.add(b.msgId)
                }
            } else if (cfg.gatewayScoreOn && peer.gwScore >= self.gwScore + cfg.focusDelta - FOCUS_EPS) { // focus
                out += Transfer(b, 1, dropLocalAfter = true, copiesKept = 0)
            }
        }
        return out
    }

    /** Apply a completed transfer on the sender side: custody drop, or keep `ceil(copies/2)`. */
    fun onSent(store: BundleStore, t: Transfer) {
        if (t.dropLocalAfter) {
            store.remove(t.bundle.msgId)
            return
        }
        val handed = t.bundle.copies - t.copiesKept
        if (handed <= 0) return
        val current = store.get(t.bundle.msgId) ?: return
        store.update(current.copy(copies = max(1, current.copies - handed)))
    }

    // ---------------------------------------------------------------- receiver

    /** Receiver side: hop + 1, `copies = copiesGiven`, buffer 4.6. Returns false if rejected, expired, delivered or duplicate. */
    fun onReceived(store: BundleStore, incoming: Bundle, copiesGiven: Int, nowSeconds: Long): Boolean =
        receive(store, incoming, copiesGiven, nowSeconds).accept

    /** Same as [onReceived] but returns the full [Admission] (for `received` / `rejected` / `evicted` / `expired` log events). */
    fun receive(store: BundleStore, incoming: Bundle, copiesGiven: Int, nowSeconds: Long): Admission {
        val stored = incoming.copy(hopCount = incoming.hopCount + 1, copies = max(1, copiesGiven))
        return store.admit(stored, buffer, nowSeconds)
    }

    companion object {
        /** Tolerance for `g_peer >= g_self + FOCUS_DELTA` so that values equal up to rounding hand over. */
        const val FOCUS_EPS: Double = 1e-9

        /** Highest priority first, then oldest created_at, then msgId (deterministic). */
        val TRANSFER_ORDER: Comparator<Bundle> =
            compareBy<Bundle> { it.priority.ordinal }.thenBy { it.createdAtMs }.thenBy { it.msgId }
    }
}
