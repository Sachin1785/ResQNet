package net.resqnet.sos.ui

import net.resqnet.sos.data.BundleEntity
import java.util.Locale

/** Pure formatting helpers for the screens (unit-tested). */
object UiFormat {
    fun ago(thenMs: Long, nowMs: Long): String {
        if (thenMs <= 0) return "never"
        val s = ((nowMs - thenMs) / 1000).coerceAtLeast(0)
        return when {
            s < 5 -> "just now"
            s < 60 -> "${s}s ago"
            s < 3600 -> "${s / 60} min ago"
            s < 86_400 -> "${s / 3600} h ago"
            else -> "${s / 86_400} d ago"
        }
    }

    /** Delivery state shown in the Messages list (MultiTierAck tiers: LOCAL_RELAY / RECEIPT / GATEWAY). */
    fun deliveryLabel(state: Int, tier: String?, own: Boolean): String = when {
        state == BundleEntity.STATE_DELIVERED || tier == "GATEWAY" -> "GATEWAY: delivered to dispatch"
        state == BundleEntity.STATE_EXPIRED -> "Expired before delivery"
        state == BundleEntity.STATE_EVICTED -> "Evicted (buffer full)"
        tier == "RECEIPT" -> "RECEIPT: receipt from the mesh"
        tier == "LOCAL_RELAY" -> "LOCAL_RELAY: passed to a neighbour"
        state == BundleEntity.STATE_HANDED_OFF -> "Handed to a better-placed phone"
        own -> "Waiting for a neighbour or gateway"
        else -> "Carrying for someone else"
    }

    fun percent(x: Double): String = String.format(Locale.ROOT, "%d%%", (x * 100).toInt().coerceIn(0, 100))

    fun score(x: Double): String = String.format(Locale.ROOT, "%.2f", x)

    fun coords(lat: Double, lng: Double): String = String.format(Locale.ROOT, "%.5f, %.5f", lat, lng)
}
