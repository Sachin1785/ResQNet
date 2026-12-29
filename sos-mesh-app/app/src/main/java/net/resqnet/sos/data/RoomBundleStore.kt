package net.resqnet.sos.data

import kotlinx.coroutines.flow.Flow
import net.resqnet.mesh.Admission
import net.resqnet.mesh.AckTier
import net.resqnet.mesh.Bundle
import net.resqnet.mesh.BundleStore
import net.resqnet.mesh.DropReason
import net.resqnet.mesh.Priority
import net.resqnet.mesh.PriorityBuffer
import java.util.concurrent.Callable

/**
 * Room implementation of mesh-core's [BundleStore] (spec section 3 node state):
 * - live bundles with their remaining `copies` (rows in [BundleEntity.STATE_CARRIED]);
 * - ack tiers per msg id, and the delivered-id set (tier GATEWAY rows, newest [ackCache] kept);
 * - [admit] runs mesh-core's [PriorityBuffer] decision and applies it in one transaction (spec 4.6).
 *
 * Semantics follow the KDoc of mesh-core's BundleStore and its InMemoryBundleStore. This phone's own
 * messages are not deleted when they leave the store: they keep a history row (delivered, handed off,
 * expired, evicted) so the Messages screen can show what happened to them. Relayed bundles are deleted.
 * All methods are thread-safe (one lock + Room transactions); GATT callbacks call them concurrently.
 */
class RoomBundleStore(
    private val db: MeshDatabase,
    private val selfOrigin: () -> String,
    private val clockMs: () -> Long = System::currentTimeMillis,
    private val ackCache: Int = ACK_CACHE,
) : BundleStore {
    /** Called after any change of the live set (refresh advertisement, notification, UI counts). */
    @Volatile var onChanged: () -> Unit = {}

    private val bundles = db.bundleDao()
    private val acks = db.ackDao()
    private val lock = Any()
    private var gatewayAcksSinceTrim = 0

    // ---- the six core methods -------------------------------------------------------------------

    override fun put(bundle: Bundle): Boolean {
        val stored = synchronized(lock) {
            db.runInTransaction(Callable<Boolean> { putLocked(bundle) })
        }
        if (stored) onChanged()
        return stored
    }

    override fun get(msgId: String): Bundle? =
        bundles.find(msgId)?.takeIf { it.state == BundleEntity.STATE_CARRIED }?.toBundle()

    override fun all(): List<Bundle> = bundles.carried().map { it.toBundle() }

    override fun remove(msgId: String) {
        val removed = synchronized(lock) { leaveStore(msgId, BundleEntity.STATE_HANDED_OFF) }
        if (removed) onChanged()
    }

    override fun markAcked(msgId: String, tier: AckTier) {
        synchronized(lock) {
            db.runInTransaction(Runnable { markAckedLocked(msgId, tier) })
        }
        if (tier == AckTier.GATEWAY) onChanged()
    }

    override fun ackTier(msgId: String): AckTier? = acks.tier(msgId)?.let(::tierOf)

    // ---- overrides of mesh-core defaults ------------------------------------------------------------

    override fun ids(): Set<String> = bundles.carriedIds().toSet()

    override fun count(): Int = bundles.carriedCount()

    override fun update(bundle: Bundle): Boolean {
        val updated = synchronized(lock) {
            db.runInTransaction(Callable<Boolean> {
                val e = bundles.find(bundle.msgId)
                if (e == null || e.state != BundleEntity.STATE_CARRIED) return@Callable false
                bundles.upsert(bundle.toEntity(own = e.own, receivedAtMs = e.receivedAtMs))
                true
            })
        }
        if (updated) onChanged()
        return updated
    }

    override fun isDelivered(msgId: String): Boolean = acks.tier(msgId) == AckTier.GATEWAY.name

    override fun markDelivered(msgId: String) = markAcked(msgId, AckTier.GATEWAY)

    override fun recentDelivered(limit: Int): List<String> = if (limit <= 0) emptyList() else acks.recentDelivered(limit)

    override fun admit(bundle: Bundle, buffer: PriorityBuffer, nowSeconds: Long): Admission {
        val result = synchronized(lock) {
            db.runInTransaction(Callable<Admission> {
                val existing = bundles.find(bundle.msgId)
                if (existing != null && existing.state == BundleEntity.STATE_CARRIED) {
                    return@Callable Admission(false, emptyList(), DropReason.DUPLICATE)
                }
                if (acks.tier(bundle.msgId) == AckTier.GATEWAY.name) {
                    return@Callable Admission(false, emptyList(), DropReason.DELIVERED)
                }
                val a = buffer.admit(all(), bundle, nowSeconds)
                a.expiredIds.forEach { leaveStore(it, BundleEntity.STATE_EXPIRED) }
                if (!a.accept) return@Callable a
                a.evictIds.forEach { leaveStore(it, BundleEntity.STATE_EVICTED) }
                if (putLocked(bundle)) a else Admission(false, emptyList(), DropReason.DUPLICATE, a.expiredIds)
            })
        }
        if (result.accept || result.expiredIds.isNotEmpty()) onChanged()
        return result
    }

    override fun purgeExpired(isExpired: (Bundle) -> Boolean): List<String> {
        val gone = synchronized(lock) {
            db.runInTransaction(Callable<List<String>> {
                bundles.carried().map { it.toBundle() }.filter(isExpired).map { b ->
                    leaveStore(b.msgId, BundleEntity.STATE_EXPIRED)
                    b.msgId
                }
            })
        }
        if (gone.isNotEmpty()) onChanged()
        return gone
    }

    // ---- app-side extras ----------------------------------------------------------------------------

    /** Runs [block] (e.g. a batch of mesh-core AckManager / mergeAcks calls) in one database transaction. */
    fun <T> transaction(block: () -> T): T = synchronized(lock) { db.runInTransaction(Callable<T> { block() }) }

    /** Bundle as stored (any state), for logging the priority of ids returned by mesh-core. */
    fun peek(msgId: String): Bundle? = bundles.find(msgId)?.toBundle()

    fun carriedCount(priority: Priority): Int = bundles.carriedCountFor(priority.name)

    /** Own messages still carried (a LOW_BATTERY node only sends these, spec 4.3). */
    fun carriedOwnCount(): Int = bundles.carriedOwnCount()

    fun observeMessages(): Flow<List<MessageRow>> = bundles.observeMessages()

    fun trimDeliveredCache() = synchronized(lock) { acks.trimDelivered(ackCache) }

    fun clearAll() {
        synchronized(lock) {
            db.runInTransaction(Runnable {
                bundles.clear()
                acks.clear()
            })
        }
        onChanged()
    }

    // ---- internals ----------------------------------------------------------------------------------

    private fun putLocked(bundle: Bundle): Boolean {
        val existing = bundles.find(bundle.msgId)
        if (existing != null && existing.state == BundleEntity.STATE_CARRIED) return false
        if (acks.tier(bundle.msgId) == AckTier.GATEWAY.name) return false
        bundles.upsert(bundle.toEntity(own = bundle.originDeviceId == selfOrigin(), receivedAtMs = clockMs()))
        return true
    }

    private fun markAckedLocked(msgId: String, tier: AckTier) {
        val current = acks.tier(msgId)?.let(::tierOf)
        if (current == null || tier.ordinal > current.ordinal) acks.upsert(AckEntity(msgId, tier.name, clockMs()))
        if (tier == AckTier.GATEWAY) {
            bundles.find(msgId)?.let { e ->
                if (e.own) bundles.setState(msgId, BundleEntity.STATE_DELIVERED) else bundles.delete(msgId)
            }
            if (++gatewayAcksSinceTrim >= TRIM_EVERY) {
                gatewayAcksSinceTrim = 0
                acks.trimDelivered(ackCache)
            }
        }
    }

    /** Takes a live bundle out of the store: own bundles keep a history row in [ownState]; relayed ones are deleted. */
    private fun leaveStore(msgId: String, ownState: Int): Boolean {
        val e = bundles.find(msgId) ?: return false
        if (e.state != BundleEntity.STATE_CARRIED) return false
        if (e.own) bundles.setState(msgId, ownState) else bundles.delete(msgId)
        return true
    }

    companion object {
        const val ACK_CACHE = 2000
        private const val TRIM_EVERY = 50

        private fun tierOf(name: String): AckTier? = runCatching { AckTier.valueOf(name) }.getOrNull()
    }
}

internal fun Bundle.toEntity(own: Boolean, receivedAtMs: Long) = BundleEntity(
    msgId = msgId,
    priority = priority.name,
    originTs = originTs,
    lat = lat,
    lng = lng,
    type = type,
    originDeviceId = originDeviceId,
    text = text,
    severity = severity,
    hopCount = hopCount,
    ttl = ttl,
    createdAtMs = createdAtMs,
    copies = copies,
    receivedAtMs = receivedAtMs,
    own = own,
    state = BundleEntity.STATE_CARRIED,
)

internal fun BundleEntity.toBundle() = Bundle(
    msgId = msgId,
    priority = runCatching { Priority.valueOf(priority) }.getOrDefault(Priority.P0),
    originTs = originTs,
    lat = lat,
    lng = lng,
    type = type,
    originDeviceId = originDeviceId,
    text = text,
    severity = severity,
    hopCount = hopCount,
    ttl = ttl,
    createdAtMs = createdAtMs,
    copies = copies,
)
