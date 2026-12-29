package net.resqnet.sos.sos

import net.resqnet.mesh.Priority

/** Backend severities (backend/domain/states.py SEVERITIES). */
enum class Severity(val wire: String, val label: String) {
    LOW("low", "Low"),
    MEDIUM("medium", "Medium"),
    HIGH("high", "High"),
    CRITICAL("critical", "Critical"),
    ;

    companion object {
        fun fromWire(s: String?): Severity? = values().firstOrNull { it.wire == s?.trim()?.lowercase() }
    }
}

/**
 * What the person can report from the Home screen, mapped to the backend incident type
 * (backend/domain/states.py INCIDENT_TYPES for P0; P1 status messages are stored, not turned into incidents)
 * and to the mesh priority class (spec section 1).
 */
enum class EmergencyType(
    val label: String,
    val wireType: String,
    val defaultSeverity: Severity,
    val priority: Priority,
) {
    MEDICAL("Medical", "medical", Severity.CRITICAL, Priority.P0),
    FIRE("Fire", "fire", Severity.CRITICAL, Priority.P0),
    TRAPPED("Trapped / collapse", "collapse", Severity.CRITICAL, Priority.P0),
    FLOOD("Flood", "flood", Severity.CRITICAL, Priority.P0),
    EARTHQUAKE("Earthquake", "earthquake", Severity.CRITICAL, Priority.P0),
    ACCIDENT("Accident", "accident", Severity.HIGH, Priority.P0),
    SECURITY("Security threat", "security", Severity.HIGH, Priority.P0),
    OTHER_SOS("Other emergency", "other", Severity.HIGH, Priority.P0),
    SAFE("I'm safe", "status_safe", Severity.LOW, Priority.P1),
    NEED_SUPPLIES("Need water / food", "status_supplies", Severity.MEDIUM, Priority.P1),
    ;

    val isSos: Boolean get() = priority == Priority.P0

    companion object {
        /** SOS types offered on the big button, in display order. */
        val SOS_TYPES: List<EmergencyType> = values().filter { it.isSos }
        val STATUS_TYPES: List<EmergencyType> = values().filter { !it.isSos }

        fun fromWire(type: String?): EmergencyType? = values().firstOrNull { it.wireType == type?.trim()?.lowercase() }

        /** Human label for any wire type, including ones created by other app versions. */
        fun labelFor(type: String): String =
            fromWire(type)?.label ?: type.replace('_', ' ').replaceFirstChar { it.uppercase() }
    }
}
