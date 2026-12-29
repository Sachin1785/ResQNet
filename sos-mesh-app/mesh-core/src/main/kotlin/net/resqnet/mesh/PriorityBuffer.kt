package net.resqnet.mesh

/** Why a bundle left (or never entered) a store. [csv] is the section 7 / section 9 name. */
enum class DropReason(val csv: String) {
    /** Removed to make room for an incoming bundle (4.6). */
    EVICTED("evicted"),
    /** Past LIFETIME_S. */
    EXPIRED("expired"),
    /** Store full and nothing evictable for this priority (4.6). */
    REJECTED_FULL("rejected_full"),
    /** Already in the store. */
    DUPLICATE("duplicate"),
    /** Id is in the delivered (anti-packet) set. */
    DELIVERED("delivered"),
}

/**
 * Result of admitting one bundle to a store.
 *
 * @property accept the incoming bundle may be stored.
 * @property evictIds bundles to remove to make room (only meaningful when [accept]; reason [DropReason.EVICTED]).
 * @property dropReason why the incoming bundle was refused; null when [accept].
 * @property expiredIds bundles past LIFETIME_S found during the check; remove them whatever [accept] is
 *   (reason [DropReason.EXPIRED]). Extension of the section 8 signature.
 */
data class Admission(
    val accept: Boolean,
    val evictIds: List<String>,
    val dropReason: DropReason?,
    val expiredIds: List<String> = emptyList(),
)

/**
 * Store admission (SOS_MESH_PROTOCOL_V2 section 4.6). Pure: decides, does not mutate. Stores apply the
 * result (see [BundleStore.admit]).
 *
 * 1. Bundles past their lifetime are purged first ([Admission.expiredIds]); an expired incoming bundle is
 *    refused with [DropReason.EXPIRED].
 * 2. A duplicate id is refused ([DropReason.DUPLICATE]).
 * 3. Below `bufferCapacity` the bundle is accepted.
 * 4. Full, priority-aware ([ProtocolConfig.usesPriorityBuffer]): take the lowest class present (P2, then
 *    P1, then P0) and in it the oldest `createdAtMs` (ties: smaller msgId). If its priority is the same as
 *    or lower than the incoming one, evict it; otherwise refuse the incoming bundle ([DropReason.REJECTED_FULL]).
 *    Repeated while the store is still over capacity (only if capacity was lowered at runtime).
 * 5. Full, plain buffer: evict the oldest `createdAtMs` regardless of priority.
 */
class PriorityBuffer(private val cfg: ProtocolConfig) {
    val capacity: Int get() = cfg.bufferCapacity

    fun isExpired(b: Bundle, nowSeconds: Long): Boolean = cfg.isExpired(b, nowSeconds)

    fun admit(current: List<Bundle>, incoming: Bundle, nowSeconds: Long): Admission {
        val expired = current.filter { isExpired(it, nowSeconds) }.map { it.msgId }
        val expiredSet = expired.toHashSet()
        val live = current.filter { it.msgId !in expiredSet }
        if (isExpired(incoming, nowSeconds)) return Admission(false, emptyList(), DropReason.EXPIRED, expired)
        if (live.any { it.msgId == incoming.msgId }) return Admission(false, emptyList(), DropReason.DUPLICATE, expired)
        if (capacity <= 0) return Admission(false, emptyList(), DropReason.REJECTED_FULL, expired)
        val needed = live.size - capacity + 1
        if (needed <= 0) return Admission(true, emptyList(), null, expired)

        val candidates = if (cfg.usesPriorityBuffer) {
            // lowest class first (highest ordinal), then oldest
            live.sortedWith(compareByDescending<Bundle> { it.priority.ordinal }.thenBy { it.createdAtMs }.thenBy { it.msgId })
        } else {
            live.sortedWith(compareBy<Bundle> { it.createdAtMs }.thenBy { it.msgId })
        }
        val evict = ArrayList<String>(needed)
        for (victim in candidates) {
            if (evict.size == needed) break
            if (cfg.usesPriorityBuffer && victim.priority.ordinal < incoming.priority.ordinal) {
                return Admission(false, emptyList(), DropReason.REJECTED_FULL, expired)
            }
            evict += victim.msgId
        }
        if (evict.size < needed) return Admission(false, emptyList(), DropReason.REJECTED_FULL, expired)
        return Admission(true, evict, null, expired)
    }
}
