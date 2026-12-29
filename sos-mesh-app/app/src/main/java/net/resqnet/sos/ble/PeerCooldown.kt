package net.resqnet.sos.ble

/**
 * Per-peer connection pacing for the GATT client:
 * - at most one contact at a time per peer ([tryBegin] / [end]);
 * - after a successful exchange, wait [successCooldownMs] before connecting to that peer again;
 * - after a failure, back off exponentially from [failureBaseMs] up to [failureMaxMs].
 * A change in the peer's advertisement (e.g. it became a gateway) can clear the wait with [reset].
 */
class PeerCooldown(
    private val successCooldownMs: Long = 30_000,
    private val failureBaseMs: Long = 5_000,
    private val failureMaxMs: Long = 120_000,
) {
    private data class State(var nextAllowedMs: Long = 0, var failures: Int = 0, var inContact: Boolean = false)

    private val peers = HashMap<String, State>()

    @Synchronized
    fun canConnect(tag: String, nowMs: Long): Boolean {
        val s = peers[tag] ?: return true
        return !s.inContact && nowMs >= s.nextAllowedMs
    }

    /** Marks the peer as in contact if allowed; returns false if it is cooling down or already in contact. */
    @Synchronized
    fun tryBegin(tag: String, nowMs: Long): Boolean {
        if (!canConnect(tag, nowMs)) return false
        peers.getOrPut(tag) { State() }.inContact = true
        return true
    }

    @Synchronized
    fun end(tag: String, success: Boolean, nowMs: Long) {
        val s = peers.getOrPut(tag) { State() }
        s.inContact = false
        if (success) {
            s.failures = 0
            s.nextAllowedMs = nowMs + successCooldownMs
        } else {
            s.failures++
            s.nextAllowedMs = nowMs + failureDelayMs(s.failures)
        }
    }

    fun failureDelayMs(failures: Int): Long {
        if (failures <= 0) return 0
        val shift = (failures - 1).coerceAtMost(20)
        return (failureBaseMs shl shift).coerceAtMost(failureMaxMs)
    }

    @Synchronized
    fun reset(tag: String) {
        peers[tag]?.let { if (!it.inContact) it.nextAllowedMs = 0 }
    }

    @Synchronized
    fun inContact(tag: String): Boolean = peers[tag]?.inContact == true

    @Synchronized
    fun nextAllowedMs(tag: String): Long = peers[tag]?.nextAllowedMs ?: 0

    @Synchronized
    fun failures(tag: String): Int = peers[tag]?.failures ?: 0
}
