package net.resqnet.sos

import net.resqnet.sos.sos.LocationValidator
import net.resqnet.sos.sos.LocationValidator.Verdict
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LocationValidatorTest {
    @Test fun acceptsARealFix() {
        assertEquals(Verdict.VALID, LocationValidator.validate(19.0760, 72.8777, accuracyM = 12f, ageMs = 3_000))
        assertTrue(LocationValidator.isValid(-33.86, 151.21))
    }

    @Test fun refusesNullIsland() {
        assertEquals(Verdict.NULL_ISLAND, LocationValidator.validate(0.0, 0.0))
        assertEquals(Verdict.NULL_ISLAND, LocationValidator.validate(0.00001, -0.00002))
        assertFalse(LocationValidator.isValid(0.0, 0.0))
    }

    @Test fun equatorOrMeridianAloneIsFine() {
        assertTrue(LocationValidator.isValid(0.0, 32.58)) // Kampala-ish longitude on the equator
        assertTrue(LocationValidator.isValid(51.48, 0.0)) // Greenwich
    }

    @Test fun refusesMissingAndNonFinite() {
        assertEquals(Verdict.MISSING, LocationValidator.validate(null, 72.0))
        assertEquals(Verdict.MISSING, LocationValidator.validate(Double.NaN, 72.0))
        assertEquals(Verdict.MISSING, LocationValidator.validate(19.0, Double.POSITIVE_INFINITY))
    }

    @Test fun refusesOutOfRange() {
        assertEquals(Verdict.OUT_OF_RANGE, LocationValidator.validate(90.5, 10.0))
        assertEquals(Verdict.OUT_OF_RANGE, LocationValidator.validate(10.0, -180.1))
    }

    @Test fun staleAndInaccurate() {
        assertEquals(Verdict.STALE, LocationValidator.validate(19.0, 72.0, ageMs = LocationValidator.MAX_AGE_MS + 1))
        assertEquals(Verdict.INACCURATE, LocationValidator.validate(19.0, 72.0, accuracyM = 5_000f))
    }

    @Test fun parsesManualEntry() {
        assertEquals(19.07 to 72.87, LocationValidator.parseManual("19.07", "72.87"))
        assertEquals(19.07 to 72.87, LocationValidator.parseManual("19.07, 72.87"))
        assertNull(LocationValidator.parseManual("0", "0"))
        assertNull(LocationValidator.parseManual("abc", "72"))
        assertNull(LocationValidator.parseManual("95", "72"))
    }
}
