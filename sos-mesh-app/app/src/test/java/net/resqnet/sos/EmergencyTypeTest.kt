package net.resqnet.sos

import net.resqnet.mesh.Priority
import net.resqnet.sos.sos.EmergencyType
import net.resqnet.sos.sos.Severity
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class EmergencyTypeTest {
    // backend/domain/states.py
    private val backendIncidentTypes = setOf(
        "fire", "medical", "accident", "rescue", "security", "natural_disaster", "flood", "earthquake",
        "collapse", "hazmat", "general", "other",
    )
    private val backendSeverities = setOf("low", "medium", "high", "critical")

    @Test fun sosTypesAreP0AndKnownToTheBackend() {
        assertTrue(EmergencyType.SOS_TYPES.isNotEmpty())
        for (t in EmergencyType.SOS_TYPES) {
            assertEquals("${t.name} priority", Priority.P0, t.priority)
            assertTrue("${t.wireType} must be a backend incident type", t.wireType in backendIncidentTypes)
        }
    }

    @Test fun statusTypesAreP1() {
        assertTrue(EmergencyType.STATUS_TYPES.isNotEmpty())
        EmergencyType.STATUS_TYPES.forEach { assertEquals(Priority.P1, it.priority) }
    }

    @Test fun severitiesMatchBackend() {
        assertEquals(backendSeverities, Severity.values().map { it.wire }.toSet())
        EmergencyType.values().forEach { assertTrue(it.defaultSeverity.wire in backendSeverities) }
    }

    @Test fun wireTypesAreLowercaseAndUnique() {
        val wires = EmergencyType.values().map { it.wireType }
        assertEquals(wires.size, wires.toSet().size)
        wires.forEach { assertEquals(it, it.lowercase()) }
    }

    @Test fun fromWireRoundTripsAndIsLenient() {
        EmergencyType.values().forEach { assertEquals(it, EmergencyType.fromWire(it.wireType)) }
        assertEquals(EmergencyType.MEDICAL, EmergencyType.fromWire(" Medical "))
        assertNull(EmergencyType.fromWire("unknown_kind"))
        assertNull(EmergencyType.fromWire(null))
    }

    @Test fun labelForUnknownTypeIsReadable() {
        assertEquals("Medical", EmergencyType.labelFor("medical"))
        assertEquals("Field test", EmergencyType.labelFor("field_test"))
    }

    @Test fun severityFromWire() {
        assertEquals(Severity.CRITICAL, Severity.fromWire("CRITICAL"))
        assertNull(Severity.fromWire("extreme"))
    }
}
