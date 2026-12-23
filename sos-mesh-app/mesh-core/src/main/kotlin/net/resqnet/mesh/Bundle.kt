package net.resqnet.mesh

import java.security.MessageDigest
import java.util.Locale

/** Bundle priority. P0 = SOS / casualty, P1 = status ("I'm safe"), P2 = bulk (photos, logs). */
enum class Priority(val ttlHops: Int, val baseForwardProbability: Double) {
    P0(12, 1.0),
    P1(6, 0.6),
    P2(3, 0.3),
}

/**
 * A DTN bundle as carried over BLE / WiFi Direct and uploaded to POST /api/mesh/sync.
 * `payloadHash` covers the fields relays must not change (hopCount/ttl may change in transit);
 * the formula is shared with the backend (routes/sos_mesh.py::payload_hash).
 */
data class Bundle(
    val msgId: String,
    val priority: Priority,
    val originTs: String,
    val lat: Double,
    val lng: Double,
    val type: String,
    val originDeviceId: String,
    val text: String? = null,
    val severity: String? = null,
    val hopCount: Int = 0,
    val ttl: Int = priority.ttlHops,
    val createdAtMs: Long = System.currentTimeMillis(),
) {
    val payloadHash: String get() = payloadHash(msgId, lat, lng, type, originTs)

    fun relayed(): Bundle = copy(hopCount = hopCount + 1)

    fun expired(): Boolean = hopCount >= ttl

    companion object {
        fun payloadHash(msgId: String, lat: Double, lng: Double, type: String, originTs: String): String {
            val canonical = String.format(Locale.ROOT, "%s|%.6f|%.6f|%s|%s", msgId, lat, lng, type.lowercase(Locale.ROOT), originTs)
            return sha256Hex(canonical.toByteArray(Charsets.UTF_8))
        }
    }
}

internal fun sha256Hex(bytes: ByteArray): String =
    MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
