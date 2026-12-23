package com.example.sosmesh.network

import com.example.sosmesh.data.SosMessage
import org.junit.Assert.assertEquals
import org.junit.Test

class SigningInterceptorTest {
    /** Same vector as mesh-core MeshCoreTest.signatureMatchesBackend (backend auth/devices.sign). */
    @Test
    fun signatureMatchesBackend() {
        assertEquals(
            "827090c520a029a7064048e8feddb7dec3602cc9f410fd34477d065acc8e6d7b",
            SigningInterceptor.sign("test-secret", 1796376000, "{\"bundles\":[]}".toByteArray()),
        )
    }

    @Test
    fun appLabelsMapToBackendTypes() {
        fun msg(emergency: String) = SosMessage("m", name = "n", latitude = 1.0, longitude = 2.0,
            emergency = emergency, timestamp = 0L)
        assertEquals("natural_disaster", msg("Natural Disaster").toBundle().type)
        assertEquals("security", msg("Security Threat").toBundle().type)
        assertEquals("critical", msg("Medical Emergency").toBundle().severity)
        assertEquals("other", msg("something new").toBundle().type)
    }
}
