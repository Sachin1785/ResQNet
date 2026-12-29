package net.resqnet.sos.data

import androidx.room.Entity
import androidx.room.Index
import androidx.room.PrimaryKey

/**
 * One bundle row. Rows in state [STATE_CARRIED] are the mesh-core BundleStore contents (they count
 * against BUFFER_CAPACITY). The other states keep this phone's own messages visible in the
 * Messages screen after they leave the store; relayed (foreign) bundles are deleted instead.
 */
@Entity(
    tableName = "bundles",
    indices = [Index("state"), Index(value = ["priority", "createdAtMs"])],
)
data class BundleEntity(
    @PrimaryKey val msgId: String,
    val priority: String, // "P0" | "P1" | "P2" (sorts lexicographically by urgency)
    val originTs: String,
    val lat: Double,
    val lng: Double,
    val type: String,
    val originDeviceId: String,
    val text: String?,
    val severity: String?,
    val hopCount: Int,
    val ttl: Int,
    val createdAtMs: Long,
    val copies: Int,
    val receivedAtMs: Long,
    val own: Boolean,
    val state: Int = STATE_CARRIED,
) {
    companion object {
        const val STATE_CARRIED = 0
        const val STATE_DELIVERED = 1 // own bundle, server acknowledged (GATEWAY tier)
        const val STATE_HANDED_OFF = 2 // own bundle, custody moved to a peer (focus phase)
        const val STATE_EXPIRED = 3 // own bundle, LIFETIME_S passed before delivery
        const val STATE_EVICTED = 4 // own bundle, evicted by the priority buffer
    }
}

/** Highest acknowledgement tier known per msg id. Tier GATEWAY rows are the delivered-id cache (ACK_CACHE). */
@Entity(tableName = "acks", indices = [Index(value = ["tier", "updatedAtMs"])])
data class AckEntity(
    @PrimaryKey val msgId: String,
    val tier: String, // AckTier.name
    val updatedAtMs: Long,
)

/** A peer seen over BLE, keyed by its 3-byte node tag (hex). */
@Entity(tableName = "peers")
data class PeerEntity(
    @PrimaryKey val tag: String,
    val address: String,
    val nodeId: String?,
    val firstSeenMs: Long,
    val lastSeenMs: Long,
    val rssi: Int,
    val batteryPct: Int,
    val flags: Int,
    val gwScore: Double,
    val bundleCount: Int,
    val contacts: Int = 0,
    val bundlesSent: Int = 0,
    val bundlesReceived: Int = 0,
    val lastContactMs: Long = 0,
    val lastResult: String? = null,
)

/** Single-row node state: stable node id and the gateway score (value + time of last aging). */
@Entity(tableName = "node_state")
data class NodeStateEntity(
    @PrimaryKey val id: Int = 0,
    val nodeId: String,
    val gwScore: Double,
    val gwScoreT: Long, // seconds
    val updatedAtMs: Long,
)

/** Row shape for the Messages screen (bundle joined with its ack tier). */
data class MessageRow(
    val msgId: String,
    val priority: String,
    val type: String,
    val severity: String?,
    val text: String?,
    val lat: Double,
    val lng: Double,
    val hopCount: Int,
    val ttl: Int,
    val copies: Int,
    val createdAtMs: Long,
    val own: Boolean,
    val state: Int,
    val tier: String?,
)
