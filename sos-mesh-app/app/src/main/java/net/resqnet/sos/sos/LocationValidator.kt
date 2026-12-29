package net.resqnet.sos.sos

import kotlin.math.abs

/**
 * Decides whether a location is good enough to put in an SOS. A (0,0) fix ("null island") is what
 * many code paths produce when there is no fix, so it is refused rather than sent to dispatch.
 */
object LocationValidator {
    enum class Verdict { VALID, MISSING, NULL_ISLAND, OUT_OF_RANGE, STALE, INACCURATE }

    const val MAX_AGE_MS = 10 * 60_000L
    const val MAX_ACCURACY_M = 2_000f
    private const val NULL_ISLAND_EPS = 1e-4

    fun validate(
        lat: Double?,
        lng: Double?,
        accuracyM: Float? = null,
        ageMs: Long? = null,
        maxAgeMs: Long = MAX_AGE_MS,
        maxAccuracyM: Float = MAX_ACCURACY_M,
    ): Verdict {
        if (lat == null || lng == null) return Verdict.MISSING
        if (lat.isNaN() || lng.isNaN() || lat.isInfinite() || lng.isInfinite()) return Verdict.MISSING
        if (lat < -90.0 || lat > 90.0 || lng < -180.0 || lng > 180.0) return Verdict.OUT_OF_RANGE
        if (abs(lat) < NULL_ISLAND_EPS && abs(lng) < NULL_ISLAND_EPS) return Verdict.NULL_ISLAND
        if (ageMs != null && ageMs > maxAgeMs) return Verdict.STALE
        if (accuracyM != null && accuracyM > maxAccuracyM) return Verdict.INACCURATE
        return Verdict.VALID
    }

    fun isValid(lat: Double?, lng: Double?): Boolean = validate(lat, lng) == Verdict.VALID

    /** Parses coordinates typed by hand ("19.07", "72.87" or "19.07, 72.87" in the first field). */
    fun parseManual(latText: String, lngText: String = ""): Pair<Double, Double>? {
        val (a, b) = if (lngText.isBlank() && latText.contains(',')) {
            latText.substringBefore(',') to latText.substringAfter(',')
        } else {
            latText to lngText
        }
        val lat = a.trim().toDoubleOrNull() ?: return null
        val lng = b.trim().toDoubleOrNull() ?: return null
        return if (isValid(lat, lng)) lat to lng else null
    }

    fun describe(v: Verdict): String = when (v) {
        Verdict.VALID -> "Location OK"
        Verdict.MISSING -> "No GPS fix yet"
        Verdict.NULL_ISLAND -> "GPS returned 0,0 (no real fix)"
        Verdict.OUT_OF_RANGE -> "Coordinates out of range"
        Verdict.STALE -> "Last known location is too old"
        Verdict.INACCURATE -> "Location is too inaccurate"
    }
}
