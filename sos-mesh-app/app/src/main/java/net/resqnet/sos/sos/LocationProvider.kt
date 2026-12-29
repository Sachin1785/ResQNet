package net.resqnet.sos.sos

import android.annotation.SuppressLint
import android.content.Context
import android.location.Location
import android.os.SystemClock
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import com.google.android.gms.tasks.CancellationTokenSource
import kotlinx.coroutines.tasks.await
import kotlinx.coroutines.withTimeoutOrNull

data class Fix(val lat: Double, val lng: Double, val accuracyM: Float?, val ageMs: Long, val provider: String?) {
    val verdict: LocationValidator.Verdict get() = LocationValidator.validate(lat, lng, accuracyM, ageMs)
}

/** Fused location for the SOS. Callers must hold ACCESS_FINE_LOCATION or ACCESS_COARSE_LOCATION. */
class LocationProvider(ctx: Context) {
    private val client = LocationServices.getFusedLocationProviderClient(ctx.applicationContext)

    @SuppressLint("MissingPermission")
    suspend fun currentFix(timeoutMs: Long = 15_000): Fix? {
        val cts = CancellationTokenSource()
        return try {
            withTimeoutOrNull(timeoutMs) {
                client.getCurrentLocation(Priority.PRIORITY_HIGH_ACCURACY, cts.token).await()
            }?.toFix()
        } catch (e: SecurityException) {
            null
        } catch (e: Exception) {
            null
        } finally {
            cts.cancel()
        }
    }

    @SuppressLint("MissingPermission")
    suspend fun lastKnown(): Fix? = try {
        client.lastLocation.await()?.toFix()
    } catch (e: Exception) {
        null
    }

    private fun Location.toFix(): Fix {
        val ageMs = (SystemClock.elapsedRealtimeNanos() - elapsedRealtimeNanos) / 1_000_000
        return Fix(latitude, longitude, if (hasAccuracy()) accuracy else null, ageMs.coerceAtLeast(0), provider)
    }
}
