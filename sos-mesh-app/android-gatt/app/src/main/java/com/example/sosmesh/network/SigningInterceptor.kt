package com.example.sosmesh.network

import okhttp3.Interceptor
import okhttp3.Response
import okio.Buffer
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * Signs every request the way the ResQNet backend expects (backend/auth/devices.py):
 *   X-Device-Id, X-Timestamp (unix seconds),
 *   X-Signature = hex(HMAC_SHA256(secret, "<timestamp>." + rawBody)).
 * Same scheme as mesh-core's GatewaySync.sign, which has a test against the backend.
 * The device id and secret are issued by a dispatcher (POST /api/mesh/devices).
 */
class SigningInterceptor(
    private val deviceId: String,
    private val secret: String,
) : Interceptor {

    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        if (deviceId.isBlank() || secret.isBlank()) return chain.proceed(request)

        val body = Buffer().also { buf -> request.body()?.writeTo(buf) }.readByteArray()
        val timestamp = System.currentTimeMillis() / 1000
        val signed = request.newBuilder()
            .header("X-Device-Id", deviceId)
            .header("X-Timestamp", timestamp.toString())
            .header("X-Signature", sign(secret, timestamp, body))
            .build()
        return chain.proceed(signed)
    }

    companion object {
        fun sign(secret: String, timestamp: Long, body: ByteArray): String {
            val mac = Mac.getInstance("HmacSHA256")
            mac.init(SecretKeySpec(secret.toByteArray(Charsets.UTF_8), "HmacSHA256"))
            mac.update("$timestamp.".toByteArray(Charsets.UTF_8))
            return mac.doFinal(body).joinToString("") { "%02x".format(it) }
        }
    }
}
