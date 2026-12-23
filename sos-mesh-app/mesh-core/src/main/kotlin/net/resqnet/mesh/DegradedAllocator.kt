package net.resqnet.mesh

import kotlin.math.asin
import kotlin.math.cos
import kotlin.math.pow
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * DegradedAllocator: when a gateway serves a cluster that cannot reach the server, suggest the
 * nearest known responder for each SOS (same rule as backend/dispatch/fallback.py). Suggestions are
 * logged with decision_layer = "degraded" and replaced by the server's dispatch once online.
 */
data class Responder(val id: String, val agency: Int, val lat: Double, val lng: Double)

data class Suggestion(val msgId: String, val responderId: String, val distanceKm: Double, val decisionLayer: String = "degraded")

object DegradedAllocator {
    private val AGENCY_FOR_TYPE = mapOf("fire" to 1, "hazmat" to 1, "medical" to 2, "accident" to 0, "security" to 0)

    fun suggest(sos: List<Bundle>, responders: List<Responder>, maxKm: Double = 50.0): List<Suggestion> {
        val free = responders.toMutableList()
        val out = mutableListOf<Suggestion>()
        for (b in sos.sortedWith(compareBy({ it.priority.ordinal }, { it.createdAtMs }))) {
            val wanted = AGENCY_FOR_TYPE[b.type]
            val pick = nearest(b, free.filter { wanted == null || it.agency == wanted }, maxKm)
                ?: if (b.priority == Priority.P0) nearest(b, free, maxKm) else null
            if (pick != null) {
                free.remove(pick.first)
                out += Suggestion(b.msgId, pick.first.id, pick.second)
            }
        }
        return out
    }

    private fun nearest(b: Bundle, candidates: List<Responder>, maxKm: Double) =
        candidates.map { it to haversineKm(b.lat, b.lng, it.lat, it.lng) }.filter { it.second <= maxKm }.minByOrNull { it.second }

    fun haversineKm(lat1: Double, lng1: Double, lat2: Double, lng2: Double): Double {
        val dLat = Math.toRadians(lat2 - lat1)
        val dLng = Math.toRadians(lng2 - lng1)
        val h = sin(dLat / 2).pow(2) + cos(Math.toRadians(lat1)) * cos(Math.toRadians(lat2)) * sin(dLng / 2).pow(2)
        return 2 * 6371.0 * asin(sqrt(h))
    }
}
