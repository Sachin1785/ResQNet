package net.resqnet.mesh

import java.security.MessageDigest
import java.util.Locale

/**
 * Bundle priority. P0 = SOS / casualty, P1 = status ("I'm safe"), P2 = bulk (photos, logs).
 *
 * The constructor values are the SOS_MESH_PROTOCOL_V2 section 2 defaults (`TTL_HOPS`, `BASE_FORWARD_P`,
 * `COPY_BUDGET`, `LIFETIME_S`). Protocol code reads the effective values from [ProtocolConfig], which
 * starts from these defaults and applies the ablation switches.
 */
enum class Priority(
    val ttlHops: Int,
    val baseForwardProbability: Double,
    val copyBudget: Int = 1,
    val lifetimeSeconds: Long = 21600,
) {
    P0(12, 1.0, 32, 21600),
    P1(6, 0.6, 8, 10800),
    P2(3, 0.3, 4, 3600),
}

/**
 * A DTN bundle as carried over BLE / WiFi Direct and uploaded to POST /api/mesh/sync.
 * `payloadHash` covers the fields relays must not change (hopCount/ttl/copies may change in transit);
 * the formula is shared with the backend (routes/sos_mesh.py::payload_hash).
 *
 * @property createdAtMs creation time at the origin, epoch milliseconds. `created_at` of the spec is
 *   `createdAtMs / 1000.0` seconds; LIFETIME_S is measured from it. It travels on the wire so every
 *   relay expires the bundle at the same moment.
 * @property copies remaining copy budget held by THIS node (spec 4.4). Not part of [payloadHash].
 *   Defaults to the section 2 `COPY_BUDGET`; use [ForwardingEngine.prepareOrigin] to set the value the
 *   configured protocol wants.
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
    val copies: Int = priority.copyBudget,
) {
    val payloadHash: String get() = payloadHash(msgId, lat, lng, type, originTs)

    /** `created_at` in whole seconds (floor). Expiry checks use [ageMillis] for exactness. */
    val createdAtSeconds: Long get() = Math.floorDiv(createdAtMs, 1000L)

    fun relayed(): Bundle = copy(hopCount = hopCount + 1)

    /** Hop TTL exhausted (`hop_count >= ttl`): not forwarded to relays any more (a gateway still gets it). */
    fun expired(): Boolean = hopCount >= ttl

    /** Age in milliseconds at [nowSeconds]. */
    fun ageMillis(nowSeconds: Long): Long = nowSeconds * 1000L - createdAtMs

    /** Lifetime check of spec 4.3: `now - created_at >= lifetimeSeconds`. */
    fun lifetimeExpired(nowSeconds: Long, lifetimeSeconds: Long): Boolean = ageMillis(nowSeconds) >= lifetimeSeconds * 1000L

    companion object {
        fun payloadHash(msgId: String, lat: Double, lng: Double, type: String, originTs: String): String {
            val canonical = String.format(Locale.ROOT, "%s|%.6f|%.6f|%s|%s", msgId, lat, lng, type.lowercase(Locale.ROOT), originTs)
            return sha256Hex(canonical.toByteArray(Charsets.UTF_8))
        }
    }
}

internal fun sha256Hex(bytes: ByteArray): String =
    MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
