package net.resqnet.sos.ble

import net.resqnet.mesh.Advertisement

/** One phone currently in radio range, keyed by its node tag hex (BLE addresses rotate; the tag does not). */
data class Neighbour(
    val tag: String,
    val address: String,
    val firstSeenMs: Long,
    val lastSeenMs: Long,
    val rssi: Int,
    val advert: Advertisement,
) {
    fun contactSeconds(nowMs: Long): Int = ((nowMs - firstSeenMs).coerceAtLeast(0) / 1000).toInt()
}

/**
 * Radio-contact bookkeeping from scan results. A contact starts when a tag is first seen (or seen
 * again after [timeoutMs] of silence) and ends when it has not been seen for [timeoutMs].
 * Feeds `neighbourCount` (adaptive density) and `contactSeconds` (burst rule) to ForwardingEngine.plan.
 * [Neighbour.firstSeenMs] also identifies the radio contact, so per-contact state (the `decided` set of
 * ForwardingEngine.plan) can be kept across several GATT sessions of the same contact.
 */
class NeighbourTable(private val timeoutMs: Long = 30_000) {
    data class Seen(val neighbour: Neighbour, val contactStarted: Boolean, val advertChanged: Boolean)

    private val byTag = LinkedHashMap<String, Neighbour>()

    @Synchronized
    fun onSeen(tag: String, address: String, rssi: Int, advert: Advertisement, nowMs: Long): Seen {
        val prev = byTag[tag]
        val fresh = prev == null || nowMs - prev.lastSeenMs > timeoutMs
        val n = Neighbour(
            tag = tag,
            address = address,
            firstSeenMs = if (fresh) nowMs else prev!!.firstSeenMs,
            lastSeenMs = nowMs,
            rssi = rssi,
            advert = advert,
        )
        byTag[tag] = n
        val changed = prev != null && !fresh && (
            prev.advert.isGateway != advert.isGateway || prev.advert.lowBattery != advert.lowBattery ||
                prev.advert.carryingP0 != advert.carryingP0 || prev.advert.bundleCount != advert.bundleCount
            )
        return Seen(n, fresh, changed)
    }

    /** Removes neighbours not seen for [timeoutMs]; returns them so the caller can log contact_end. */
    @Synchronized
    fun expire(nowMs: Long): List<Neighbour> {
        val gone = byTag.values.filter { nowMs - it.lastSeenMs > timeoutMs }
        gone.forEach { byTag.remove(it.tag) }
        return gone
    }

    @Synchronized
    fun active(nowMs: Long): List<Neighbour> = byTag.values.filter { nowMs - it.lastSeenMs <= timeoutMs }

    @Synchronized
    fun activeCount(nowMs: Long): Int = byTag.values.count { nowMs - it.lastSeenMs <= timeoutMs }

    @Synchronized
    fun get(tag: String): Neighbour? = byTag[tag]

    @Synchronized
    fun byAddress(address: String): Neighbour? = byTag.values.firstOrNull { it.address == address }

    @Synchronized
    fun contactSeconds(tag: String, nowMs: Long): Int = byTag[tag]?.contactSeconds(nowMs) ?: 0

    @Synchronized
    fun clear(): List<Neighbour> = byTag.values.toList().also { byTag.clear() }
}
