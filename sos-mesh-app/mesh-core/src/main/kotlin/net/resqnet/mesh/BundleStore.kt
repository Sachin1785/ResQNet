package net.resqnet.mesh

import kotlin.math.ln
import kotlin.math.max
import kotlin.math.roundToInt

/**
 * Persistence boundary. The Android app implements this with Room; tests use [InMemoryBundleStore].
 *
 * A store holds the bundles this node carries (live bundles) and remembers acknowledgement tiers,
 * including the delivered-id set (anti-packets, `delivered` of spec section 3).
 * All methods must be safe to call from several threads (the app serves GATT callbacks concurrently).
 *
 * Only the first six methods are abstract. The others have default implementations written in terms of
 * them, so an older implementation keeps compiling; override them where the default is too slow or,
 * for [recentDelivered], where it cannot work (the default returns an empty list, which means this node
 * never advertises anti-packets).
 */
interface BundleStore {
    /**
     * Raw insert, no capacity or lifetime check. Returns false (and changes nothing) if a bundle with the
     * same msgId is already stored or the id is delivered. Protocol code uses [admit] instead.
     */
    fun put(bundle: Bundle): Boolean

    /** The live bundle with this id, or null (absent, removed, or delivered). */
    fun get(msgId: String): Bundle?

    /** All live bundles. Order is not significant. */
    fun all(): List<Bundle>

    /** Remove a live bundle; no-op if absent. Does not mark it delivered. */
    fun remove(msgId: String)

    /**
     * Raise the ack tier of [msgId] to [tier] (never lowers it). [AckTier.GATEWAY] means delivered: the
     * bundle is removed (or hidden from [get]/[all]) and the id joins the delivered set so it is never
     * re-accepted by [put]. Works for ids the store has never held.
     */
    fun markAcked(msgId: String, tier: AckTier)

    /** Highest ack tier seen for [msgId], or null. */
    fun ackTier(msgId: String): AckTier?

    /** Ids of all live bundles. */
    fun ids(): Set<String> = all().map { it.msgId }.toSet()

    /** Number of live bundles. */
    fun count(): Int = all().size

    /**
     * Replace the stored bundle that has the same msgId (used to change `copies`). Returns false if no
     * such bundle is stored.
     */
    fun update(bundle: Bundle): Boolean {
        if (get(bundle.msgId) == null) return false
        remove(bundle.msgId)
        return put(bundle)
    }

    /** True if [msgId] is in the delivered set. */
    fun isDelivered(msgId: String): Boolean = ackTier(msgId) == AckTier.GATEWAY

    /** Add [msgId] to the delivered set and drop the bundle (same as `markAcked(msgId, GATEWAY)`). */
    fun markDelivered(msgId: String) {
        markAcked(msgId, AckTier.GATEWAY)
    }

    /**
     * Up to [limit] most recently delivered ids, most recent first. The delivered set holds at most
     * `ACK_CACHE` ids, oldest evicted first. Default: empty (override it, or no anti-packets are sent).
     */
    fun recentDelivered(limit: Int): List<String> = emptyList()

    /**
     * Admit [bundle] through the section 4.6 buffer and apply the result: refuse duplicates
     * ([DropReason.DUPLICATE]) and delivered ids ([DropReason.DELIVERED]); otherwise ask [buffer], remove
     * the expired ids it reports (always), and if accepted remove the evicted ids and [put] the bundle.
     * The returned [Admission] tells the caller what to log. Should run atomically (the in-memory store
     * synchronizes; a Room store should run it in a transaction).
     */
    fun admit(bundle: Bundle, buffer: PriorityBuffer, nowSeconds: Long): Admission {
        if (get(bundle.msgId) != null) return Admission(false, emptyList(), DropReason.DUPLICATE)
        if (isDelivered(bundle.msgId)) return Admission(false, emptyList(), DropReason.DELIVERED)
        val a = buffer.admit(all(), bundle, nowSeconds)
        a.expiredIds.forEach { remove(it) }
        if (!a.accept) return a
        a.evictIds.forEach { remove(it) }
        return if (put(bundle)) a else Admission(false, emptyList(), DropReason.DUPLICATE, a.expiredIds)
    }

    /** Remove every live bundle for which [isExpired] is true; returns their ids. */
    fun purgeExpired(isExpired: (Bundle) -> Boolean): List<String> {
        val gone = all().filter(isExpired).map { it.msgId }
        gone.forEach { remove(it) }
        return gone
    }
}

/** Insertion/refresh-ordered set with a size cap; the oldest entry is evicted first. */
private class BoundedLru<V>(private val cap: Int) : LinkedHashMap<String, V>(16, 0.75f, true) {
    override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, V>?): Boolean = size > cap
}

/**
 * In-memory [BundleStore] for tests and the simulators' reference behaviour.
 * Capacity and eviction come from the [PriorityBuffer] passed to [admit] (its `bufferCapacity`);
 * the delivered set keeps the [ackCacheSize] most recently delivered ids (LRU, `ACK_CACHE`).
 */
class InMemoryBundleStore(val ackCacheSize: Int = 2000) : BundleStore {
    private val bundles = LinkedHashMap<String, Bundle>()
    private val tiers = BoundedLru<AckTier>(ackCacheSize)
    private val delivered = BoundedLru<Unit>(ackCacheSize)

    @Synchronized override fun put(bundle: Bundle): Boolean {
        if (bundle.msgId in bundles || delivered.containsKey(bundle.msgId)) return false
        bundles[bundle.msgId] = bundle
        return true
    }

    @Synchronized override fun get(msgId: String) = bundles[msgId]
    @Synchronized override fun all() = bundles.values.toList()
    @Synchronized override fun ids(): Set<String> = bundles.keys.toSet()
    @Synchronized override fun count(): Int = bundles.size
    @Synchronized override fun remove(msgId: String) { bundles.remove(msgId) }

    @Synchronized override fun update(bundle: Bundle): Boolean {
        if (bundle.msgId !in bundles) return false
        bundles[bundle.msgId] = bundle
        return true
    }

    @Synchronized override fun markAcked(msgId: String, tier: AckTier) {
        if (delivered.containsKey(msgId)) {
            if (tier == AckTier.GATEWAY) delivered[msgId] = Unit // refresh recency
            return
        }
        if (tier == AckTier.GATEWAY) {
            tiers.remove(msgId)
            delivered[msgId] = Unit
            bundles.remove(msgId) // delivered: stop carrying it
            return
        }
        val current = tiers[msgId]
        if (current == null || tier.ordinal > current.ordinal) tiers[msgId] = tier
    }

    @Synchronized override fun ackTier(msgId: String): AckTier? =
        if (delivered.containsKey(msgId)) AckTier.GATEWAY else tiers[msgId]

    @Synchronized override fun isDelivered(msgId: String): Boolean = delivered.containsKey(msgId)

    @Synchronized override fun recentDelivered(limit: Int): List<String> =
        if (limit <= 0) emptyList() else delivered.keys.toList().asReversed().take(limit)

    @Synchronized override fun admit(bundle: Bundle, buffer: PriorityBuffer, nowSeconds: Long): Admission =
        super.admit(bundle, buffer, nowSeconds)

    @Synchronized override fun purgeExpired(isExpired: (Bundle) -> Boolean): List<String> = super.purgeExpired(isExpired)
}

/**
 * OfferHash: a compact Bloom-filter summary of the bundle ids a node holds, exchanged in the
 * first BLE GATT read so peers only transfer what the other side is missing.
 * False positives (a missing bundle treated as present) are recovered on the next contact.
 */
class OfferHash(val bits: Int, val hashes: Int, private val words: LongArray = LongArray((bits + 63) / 64)) {
    fun add(id: String) = positions(id).forEach { words[it ushr 6] = words[it ushr 6] or (1L shl (it and 63)) }

    fun mightContain(id: String) = positions(id).all { words[it ushr 6] and (1L shl (it and 63)) != 0L }

    fun toBytes(): ByteArray {
        val out = ByteArray(words.size * 8)
        words.forEachIndexed { i, w -> for (b in 0 until 8) out[i * 8 + b] = (w ushr (8 * b)).toByte() }
        return out
    }

    override fun equals(other: Any?): Boolean =
        other is OfferHash && other.bits == bits && other.hashes == hashes && other.words.contentEquals(words)

    override fun hashCode(): Int = (bits * 31 + hashes) * 31 + words.contentHashCode()

    override fun toString(): String = "OfferHash(bits=$bits, hashes=$hashes)"

    private fun positions(id: String): List<Int> {
        val h = sha256Hex(id.toByteArray())
        val h1 = h.substring(0, 8).toLong(16)
        val h2 = h.substring(8, 16).toLong(16)
        return (0 until hashes).map { ((h1 + it * h2) % bits).toInt().let { v -> if (v < 0) v + bits else v } }
    }

    companion object {
        /** Size for n ids at false-positive rate p (standard Bloom formulas). */
        fun forCapacity(n: Int, p: Double = 0.01): OfferHash {
            val m = max(64, (-(max(n, 1)) * ln(p) / (ln(2.0) * ln(2.0))).roundToInt())
            val k = max(1, (m.toDouble() / max(n, 1) * ln(2.0)).roundToInt())
            return OfferHash(m, k)
        }

        fun of(ids: Collection<String>, p: Double = 0.01) = forCapacity(ids.size, p).also { f -> ids.forEach(f::add) }

        fun fromBytes(bits: Int, hashes: Int, bytes: ByteArray): OfferHash {
            val words = LongArray((bits + 63) / 64)
            for (i in words.indices) {
                var w = 0L
                for (b in 0 until 8) w = w or ((bytes[i * 8 + b].toLong() and 0xff) shl (8 * b))
                words[i] = w
            }
            return OfferHash(bits, hashes, words)
        }
    }
}

/** Bundles the peer (summarised by [peerOffer]) is probably missing, highest priority first. */
fun missingFor(store: BundleStore, peerOffer: OfferHash): List<Bundle> =
    store.all().filterNot { peerOffer.mightContain(it.msgId) }.sortedWith(compareBy({ it.priority.ordinal }, { it.createdAtMs }))
