package net.resqnet.mesh

import kotlin.math.ln
import kotlin.math.max
import kotlin.math.roundToInt

/** Persistence boundary. The Android app implements this with Room; tests use [InMemoryBundleStore]. */
interface BundleStore {
    fun put(bundle: Bundle): Boolean
    fun get(msgId: String): Bundle?
    fun all(): List<Bundle>
    fun remove(msgId: String)
    fun markAcked(msgId: String, tier: AckTier)
    fun ackTier(msgId: String): AckTier?
    fun ids(): Set<String> = all().map { it.msgId }.toSet()
}

class InMemoryBundleStore : BundleStore {
    private val bundles = LinkedHashMap<String, Bundle>()
    private val acks = HashMap<String, AckTier>()

    @Synchronized override fun put(bundle: Bundle): Boolean {
        if (bundle.msgId in bundles || acks[bundle.msgId] == AckTier.GATEWAY) return false
        bundles[bundle.msgId] = bundle
        return true
    }

    @Synchronized override fun get(msgId: String) = bundles[msgId]
    @Synchronized override fun all() = bundles.values.toList()
    @Synchronized override fun remove(msgId: String) { bundles.remove(msgId) }

    @Synchronized override fun markAcked(msgId: String, tier: AckTier) {
        val current = acks[msgId]
        if (current == null || tier.ordinal > current.ordinal) acks[msgId] = tier
        if (tier == AckTier.GATEWAY) bundles.remove(msgId) // delivered: stop carrying it
    }

    @Synchronized override fun ackTier(msgId: String) = acks[msgId]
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
