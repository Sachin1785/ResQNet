package net.resqnet.sos.mesh

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.channels.BufferOverflow
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.asSharedFlow
import net.resqnet.mesh.AckManager
import net.resqnet.mesh.Admission
import net.resqnet.mesh.Advertisement
import net.resqnet.mesh.Bundle
import net.resqnet.mesh.FieldEvent
import net.resqnet.mesh.ForwardingEngine
import net.resqnet.mesh.GatewayScore
import net.resqnet.mesh.Hello
import net.resqnet.mesh.OfferHash
import net.resqnet.mesh.Priority
import net.resqnet.mesh.ProtocolConfig
import net.resqnet.mesh.Wire
import net.resqnet.mesh.WireFormatException
import net.resqnet.sos.ble.BleUuids
import net.resqnet.sos.data.NodeStateRepository
import net.resqnet.sos.data.PeerRepository
import net.resqnet.sos.data.RoomBundleStore
import net.resqnet.sos.fieldlog.FieldLogText
import net.resqnet.sos.fieldlog.FieldLogger
import java.util.Locale

/**
 * The protocol side of this phone: node state (spec section 3), the contact sequence (4.2) as GATT
 * client, and the receiver side for bundles written to our GATT server. Every forwarding decision comes
 * from mesh-core (ForwardingEngine, GatewayScore, PriorityBuffer through the store's admit, Wire);
 * this class only sequences the calls and logs them. Radio-free, so tests can drive it with fakes.
 */
class MeshNode(
    val store: RoomBundleStore,
    private val config: () -> ProtocolConfig,
    /** Hello.nodeId and the originDeviceId of every bundle this phone creates (mesh-core requires both equal). */
    val nodeId: String,
    private val log: FieldLogger,
    private val peers: PeerRepository?,
    private val nodeState: NodeStateRepository?,
    private val clockMs: () -> Long = System::currentTimeMillis,
) {
    val nodeTag: String = String.format(Locale.ROOT, "%06x", Advertisement.nodeTag(nodeId) and 0xFFFFFF)

    @Volatile var battery: Double = 1.0
    @Volatile var online: Boolean = false
    @Volatile var credentialsSet: Boolean = false

    /** A phone is a gateway while it has validated internet and credentials to upload with. */
    val isGateway: Boolean get() = online && credentialsSet

    private var engineFor: Pair<ProtocolConfig, ForwardingEngine>? = null
    private var scoreFor: Pair<ProtocolConfig, GatewayScore>? = null
    private val ackManager = AckManager(store)

    /** Signals the uploader (conflated: many requests, one upload). */
    val uploadRequests = Channel<Unit>(Channel.CONFLATED)

    private val _changes = MutableSharedFlow<Unit>(extraBufferCapacity = 1, onBufferOverflow = BufferOverflow.DROP_OLDEST)

    /** Emits when the store changed (refresh advertisement, notification, UI counts). */
    val changes: SharedFlow<Unit> = _changes.asSharedFlow()

    init {
        store.onChanged = { _changes.tryEmit(Unit) }
    }

    fun notifyChanged() {
        _changes.tryEmit(Unit)
    }

    fun requestUpload() {
        uploadRequests.trySend(Unit)
    }

    private fun nowS() = clockMs() / 1000

    @Synchronized
    fun engine(cfg: ProtocolConfig = config()): ForwardingEngine {
        val cached = engineFor
        if (cached != null && cached.first == cfg) return cached.second
        return ForwardingEngine(cfg).also { engineFor = cfg to it }
    }

    /** mesh-core GatewayScore for [cfg]; re-created (seeded with the current value) when the config changes. */
    @Synchronized
    fun score(cfg: ProtocolConfig = config()): GatewayScore {
        val cached = scoreFor
        if (cached != null && cached.first == cfg) return cached.second
        val (seed, seedT) = cached?.second?.let { it.storedValue to it.storedTimeSeconds }
            ?: nodeState?.lastGatewayScore()?.let { it.first to it.second }
            ?: (0.0 to null)
        return GatewayScore(cfg, isGateway = { isGateway }, initialValue = seed, initialTimeSeconds = seedT)
            .also { scoreFor = cfg to it }
    }

    fun lowBattery(cfg: ProtocolConfig = config()): Boolean = cfg.isLowBattery(battery, isGateway)

    fun gatewayScore(nowSeconds: Long = nowS()): Double = score().value(nowSeconds)

    /**
     * Spec 4.1 update from a peer's advertisement (gateway flag, gw_score quantised to 1/255) for contacts in
     * which no HELLO is read by this phone. The caller makes sure it runs at most once per radio contact
     * (MeshService.scoreFromAdvert, shared with [ContactContext.updateScore]).
     */
    fun onPeerAdvert(peerIsGateway: Boolean, peerScore: Double) {
        score().onContact(peerIsGateway, peerScore, nowS())
        notifyChanged() // gw_score is in our advertisement
    }

    fun carryingP0(): Boolean = store.carriedCount(Priority.P0) > 0

    fun hello(cfg: ProtocolConfig = config(), nowSeconds: Long = nowS()): Hello =
        engine(cfg).hello(nodeId, battery, isGateway, score(cfg).value(nowSeconds), store)

    fun advert(): Advertisement = Advertisement.of(hello(), store.count(), carryingP0())

    // ---- GATT server side -------------------------------------------------------------------------

    /**
     * HELLO value, at most 512 bytes (one GATT attribute). Wire.encodeHelloFitting drops old delivered
     * ids first; if the offer of a full store still does not fit, fall back to a sparser Bloom filter
     * (more false positives: the peer may skip a bundle we lack, recovered at a later contact).
     */
    fun helloPayload(): ByteArray {
        val mine = hello()
        val bytes = Wire.encodeHelloFitting(mine)
        if (bytes.size <= BleUuids.MAX_ATTRIBUTE_BYTES) return bytes
        for (fp in doubleArrayOf(0.05, 0.2)) {
            val smaller = Wire.encodeHelloFitting(mine.copy(offer = OfferHash.of(store.ids(), fp)))
            if (smaller.size <= BleUuids.MAX_ATTRIBUTE_BYTES) return smaller
        }
        return Wire.encodeHelloFitting(mine.copy(offer = OfferHash.of(emptyList())))
    }

    fun acksPayload(): ByteArray = Wire.encodeAcksFitting(engine().acksPayload(store))

    /** Receiver rules for a bundle written to our BUNDLE characteristic. Returns true if stored. */
    fun onBundleReceived(bytes: ByteArray, peerLabel: String, rssi: Int?): Boolean {
        val cfg = config()
        val b = try {
            Wire.decodeBundle(bytes)
        } catch (e: WireFormatException) {
            log.log(FieldEvent.REJECTED, peer = peerLabel, bytes = bytes.size, rssi = rssi, detail = FieldLogText.detail("reason" to "bad_format"))
            return false
        }
        val prios = prioritySnapshot(cfg, nowS())
        val a = engine(cfg).receive(store, b, b.copies, nowS())
        logAdmission(a, b, prios, peerLabel, bytes.size, rssi)
        if (a.accept) {
            log.log(
                FieldEvent.RECEIVED, peer = peerLabel, msgId = b.msgId, priority = b.priority, bytes = bytes.size, rssi = rssi,
                detail = FieldLogText.detail("hops" to b.hopCount + 1, "copies" to b.copies),
            )
            if (isGateway) requestUpload()
        }
        return a.accept
    }

    // ---- origin -----------------------------------------------------------------------------------

    /** Stores a bundle created on this phone (ttl and copies set by mesh-core for the protocol). */
    fun originate(b: Bundle, source: String): Admission {
        require(b.originDeviceId == nodeId) { "own bundles must carry originDeviceId = nodeId" }
        val cfg = config()
        val prios = prioritySnapshot(cfg, nowS())
        val engine = engine(cfg)
        val a = engine.originate(store, b, nowS())
        logAdmission(a, b, prios, peer = null, bytes = null, rssi = null)
        if (a.accept) {
            val stored = store.get(b.msgId) ?: engine.prepareOrigin(b)
            log.log(
                FieldEvent.CREATED, msgId = b.msgId, priority = b.priority,
                detail = FieldLogText.detail("type" to b.type, "ttl" to stored.ttl, "copies" to stored.copies, "source" to source),
            )
            requestUpload()
        }
        return a
    }

    // ---- GATT client side: one session of a contact -------------------------------------------------

    /**
     * Spec 4.2 as the connecting side (mesh-core README "Driving a contact"): purge expired, read the
     * peer's HELLO and ACKS, merge both, update the gateway score from the peer's pre-contact value,
     * plan with this node's updated score, and write each Transfer until done or the deadline.
     * [decided] is the per-contact set of ForwardingEngine.plan (one per radio contact, shared by its sessions).
     */
    suspend fun runClientContact(link: PeerLink, ctx: ContactContext, decided: MutableSet<String>): ContactOutcome {
        val cfg = config()
        val engine = engine(cfg)
        val score = score(cfg)
        val nowS = nowS()
        purgeExpired()
        val mine = engine.hello(nodeId, battery, isGateway, score.value(nowS), store)

        val helloBytes = link.readHello()
        val peer = Wire.decodeHello(helloBytes)
        log.log(
            FieldEvent.HELLO, peer = peer.nodeId, bytes = helloBytes.size, rssi = ctx.rssi,
            detail = FieldLogText.detail(
                "gateway" to peer.isGateway, "gw_score" to fmt(peer.gwScore), "low_battery" to peer.lowBattery,
                "peer_battery" to fmt(peer.battery), "peer_protocol" to peer.protocol.wireName,
                "delivered" to peer.recentDelivered.size, "tag" to ctx.peerTag, "contact_s" to ctx.contactSeconds,
            ),
        )

        var merged = 0
        var sent = 0
        var refused = 0
        var bytes = 0L
        var planned = 0
        var scoreUpdated = false
        var error: String? = null
        try {
            if (cfg.acks) {
                val peerAcks = Wire.decodeAcks(link.readAcks())
                val offered = (peer.recentDelivered + peerAcks).toSet()
                val dropped = store.transaction { engine.mergeAcks(store, peer) + engine.mergeAcks(store, peerAcks) }
                merged = dropped.size
                if (dropped.isNotEmpty()) {
                    log.log(
                        FieldEvent.ACK_MERGED, peer = peer.nodeId, rssi = ctx.rssi,
                        detail = FieldLogText.detail("dropped" to dropped.size, "offered" to offered.size),
                    )
                }
            }

            if (ctx.updateScore) { // once per radio contact; re-plan sessions of the same contact skip it
                score.onContact(peer.isGateway, peer.gwScore, nowS)
                scoreUpdated = true
            }

            val transfers = engine.plan(
                mine.copy(gwScore = score.value(nowS)), peer, store,
                ctx.neighbourCount, ctx.contactSeconds, nowS, decided,
            )
            planned = transfers.size
            for (t in transfers) {
                if (clockMs() > ctx.deadlineMs) break // contact time used up; the rest waits for the next session
                if (store.get(t.bundle.msgId) == null) continue // acked or dropped since planning
                val payload = Wire.encodeTransfer(t)
                val started = clockMs()
                val result = link.writeBundle(payload)
                val ms = (clockMs() - started).coerceAtLeast(1)
                when (result) {
                    WriteResult.STORED -> {
                        engine.onSent(store, t)
                        if (t.bundle.originDeviceId == nodeId) ackManager.onRelayed(t.bundle.msgId)
                        sent++
                        bytes += payload.size
                    }
                    WriteResult.REFUSED -> refused++
                }
                log.log(
                    FieldEvent.SENT, peer = peer.nodeId, msgId = t.bundle.msgId, priority = t.bundle.priority,
                    bytes = payload.size, rssi = ctx.rssi,
                    detail = FieldLogText.detail(
                        "result" to result.name.lowercase(Locale.ROOT), "copies" to t.copiesGiven, "kept" to t.copiesKept,
                        "custody" to t.dropLocalAfter, "to_gateway" to t.toGateway, "ms" to ms,
                        "kbps" to fmt(payload.size * 8.0 / ms), "mtu" to ctx.mtu,
                    ),
                )
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            error = e.message ?: e.javaClass.simpleName
        }
        if (sent > 0) notifyChanged()
        peers?.onContact(
            ctx.peerTag, peer.nodeId, sent = sent, received = 0,
            result = error?.let { "error: $it" } ?: "sent $sent/$planned", nowMs = clockMs(),
        )
        return ContactOutcome(peer.nodeId, peer.isGateway, sent, refused, planned, bytes, merged, error, scoreUpdated)
    }

    // ---- housekeeping -----------------------------------------------------------------------------

    /**
     * Drops bundles past LIFETIME_S (spec 2) and logs them with their priority. Relayed bundles are deleted from
     * the store, so the priority is captured by the predicate before deletion. Same predicate as mesh-core's
     * ForwardingEngine.purgeExpired (`ProtocolConfig.isExpired`), called on the store directly for that reason.
     */
    fun purgeExpired(): List<String> {
        val cfg = config()
        val now = nowS()
        val prios = HashMap<String, Priority>()
        val ids = store.purgeExpired { b -> cfg.isExpired(b, now).also { if (it) prios[b.msgId] = b.priority } }
        ids.forEach { id ->
            log.log(FieldEvent.EXPIRED, msgId = id, priority = prios[id] ?: store.peek(id)?.priority, detail = "lifetime")
        }
        return ids
    }

    fun persistGatewayScore() {
        val s = score()
        s.value(nowS()) // commit aging
        nodeState?.saveGatewayScore(s.storedValue, s.storedTimeSeconds)
    }

    /**
     * Priorities of the bundles admission may drop (relayed rows are deleted before the log row is written):
     * every live bundle when an eviction is possible, else only the expired ones admit() will purge.
     */
    private fun prioritySnapshot(cfg: ProtocolConfig, nowSeconds: Long): Map<String, Priority> {
        val live = store.all()
        val full = live.size >= cfg.bufferCapacity - 1
        return live.filter { full || cfg.isExpired(it, nowSeconds) }.associate { it.msgId to it.priority }
    }

    private fun logAdmission(a: Admission, b: Bundle, prios: Map<String, Priority>, peer: String?, bytes: Int?, rssi: Int?) {
        a.expiredIds.forEach { id ->
            log.log(FieldEvent.EXPIRED, msgId = id, priority = prios[id] ?: store.peek(id)?.priority, detail = "lifetime")
        }
        a.evictIds.forEach { id ->
            log.log(
                FieldEvent.EVICTED, msgId = id, priority = prios[id] ?: store.peek(id)?.priority,
                detail = FieldLogText.detail("for" to b.msgId, "for_priority" to b.priority.name),
            )
        }
        if (!a.accept) {
            log.log(
                FieldEvent.REJECTED, peer = peer, msgId = b.msgId, priority = b.priority, bytes = bytes, rssi = rssi,
                detail = FieldLogText.detail("reason" to (a.dropReason?.csv ?: "rejected")), // analyser reads reason=
            )
        }
    }

    private fun fmt(d: Double) = String.format(Locale.ROOT, "%.3f", d)
}
