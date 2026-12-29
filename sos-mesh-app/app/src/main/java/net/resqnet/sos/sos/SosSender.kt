package net.resqnet.sos.sos

import net.resqnet.mesh.Bundle
import net.resqnet.mesh.Priority
import net.resqnet.sos.MeshGraph
import java.time.Instant
import java.util.UUID

/** Creates this phone's own messages and hands them to mesh-core (ForwardingEngine.originate). */
class SosSender(private val graph: MeshGraph) {
    sealed interface Result {
        data class Stored(val bundle: Bundle) : Result
        data class Refused(val reason: String) : Result
    }

    /**
     * Stores an SOS / status message. The location must already have passed [LocationValidator]
     * (the UI never passes a (0,0) or out-of-range position).
     */
    fun send(
        type: EmergencyType,
        severity: Severity,
        note: String?,
        lat: Double,
        lng: Double,
        locationNote: String? = null,
    ): Result {
        if (!LocationValidator.isValid(lat, lng)) return Result.Refused("invalid location")
        val text = listOfNotNull(note?.trim()?.takeIf { it.isNotEmpty() }, locationNote).joinToString("\n").ifEmpty { null }
        return store(type.priority, type.wireType, severity.wire, text, lat, lng, "ui")
    }

    /**
     * Field-trial traffic generator: [count] bundles of [priority] with a body of about [bodyBytes].
     * P0 test bundles become incidents on the backend (type "other"): use a test backend for trials.
     */
    fun generateTestTraffic(count: Int, priority: Priority, lat: Double, lng: Double, bodyBytes: Int): Int {
        var stored = 0
        repeat(count) { i ->
            val head = "FIELD TRIAL TEST $i "
            val body = head + "x".repeat((bodyBytes - head.length).coerceIn(0, MAX_TEXT - head.length))
            if (store(priority, "field_test", null, body, lat, lng, "test") is Result.Stored) stored++
        }
        return stored
    }

    private fun store(priority: Priority, type: String, severity: String?, text: String?, lat: Double, lng: Double, source: String): Result {
        val now = System.currentTimeMillis()
        val b = Bundle(
            msgId = UUID.randomUUID().toString(),
            priority = priority,
            originTs = Instant.ofEpochMilli(now).toString(),
            lat = lat,
            lng = lng,
            type = type,
            originDeviceId = graph.nodeId, // must equal Hello.nodeId (LOW_BATTERY rule)
            text = text?.take(MAX_TEXT),
            severity = severity,
            createdAtMs = now,
        )
        val a = graph.node.originate(b, source)
        if (!a.accept) return Result.Refused(a.dropReason?.csv ?: "refused by the store")
        return Result.Stored(graph.store.get(b.msgId) ?: b)
    }

    companion object {
        /** The backend accepts text up to 1000 characters. */
        const val MAX_TEXT = 1000
    }
}
