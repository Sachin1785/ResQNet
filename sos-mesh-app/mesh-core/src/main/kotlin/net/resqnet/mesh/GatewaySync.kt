package net.resqnet.mesh

import java.net.HttpURLConnection
import java.net.URL
import java.util.Locale
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * Uploads stored bundles to POST {api}/mesh/sync when this phone regains connectivity.
 *
 * Auth (backend auth/devices.py): X-Device-Id, X-Timestamp (unix s),
 * X-Signature = hex(HMAC_SHA256(secret, "<timestamp>." + rawBody)).
 * The device secret is issued once by a dispatcher (POST /api/mesh/devices); on Android it is
 * kept in the Keystore-backed EncryptedSharedPreferences.
 */
class GatewaySync(
    private val apiBase: String,
    private val deviceId: String,
    private val secret: String,
    private val http: (url: String, headers: Map<String, String>, body: ByteArray) -> Pair<Int, String> = ::post,
) {
    data class Result(val httpStatus: Int, val acks: Map<String, ServerAck>)

    fun sync(bundles: List<Bundle>, nowSeconds: Long = System.currentTimeMillis() / 1000): Result {
        if (bundles.isEmpty()) return Result(204, emptyMap())
        val body = toJson(deviceId, bundles).toByteArray(Charsets.UTF_8)
        val headers = mapOf(
            "Content-Type" to "application/json",
            "X-Device-Id" to deviceId,
            "X-Timestamp" to nowSeconds.toString(),
            "X-Signature" to sign(secret, nowSeconds, body),
        )
        val (status, response) = http("${apiBase.trimEnd('/')}/mesh/sync", headers, body)
        return Result(status, if (status == 200) parseAcks(response) else emptyMap())
    }

    companion object {
        fun sign(secret: String, timestamp: Long, body: ByteArray): String {
            val mac = Mac.getInstance("HmacSHA256")
            mac.init(SecretKeySpec(secret.toByteArray(Charsets.UTF_8), "HmacSHA256"))
            mac.update("$timestamp.".toByteArray(Charsets.UTF_8))
            return mac.doFinal(body).joinToString("") { "%02x".format(it) }
        }

        fun toJson(deviceId: String, bundles: List<Bundle>): String = buildString {
            append("{\"gateway_id\":").append(q(deviceId)).append(",\"bundles\":[")
            bundles.forEachIndexed { i, b ->
                if (i > 0) append(',')
                append('{')
                append("\"msg_id\":").append(q(b.msgId))
                append(",\"priority\":").append(q(b.priority.name))
                append(",\"origin_ts\":").append(q(b.originTs))
                append(",\"lat\":").append(String.format(Locale.ROOT, "%.6f", b.lat))
                append(",\"lng\":").append(String.format(Locale.ROOT, "%.6f", b.lng))
                append(",\"type\":").append(q(b.type))
                append(",\"hop_count\":").append(b.hopCount)
                append(",\"ttl\":").append(b.ttl)
                append(",\"origin_device_id\":").append(q(b.originDeviceId))
                append(",\"payload_hash\":").append(q(b.payloadHash))
                b.text?.let { append(",\"text\":").append(q(it)) }
                b.severity?.let { append(",\"severity\":").append(q(it)) }
                append('}')
            }
            append("]}")
        }

        private val ACK = Regex("\\{[^{}]*?\"msg_id\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"[^{}]*?\"status\"\\s*:\\s*\"(\\w+)\"[^{}]*?}")

        /** Minimal parser for {"acks":[{"msg_id":..., "status":...}, ...]} (no JSON dependency). */
        fun parseAcks(json: String): Map<String, ServerAck> =
            ACK.findAll(json).associate { m ->
                m.groupValues[1] to ServerAck.valueOf(m.groupValues[2].uppercase(Locale.ROOT))
            }

        private fun q(s: String) = buildString {
            append('"')
            for (c in s) when (c) {
                '"' -> append("\\\"")
                '\\' -> append("\\\\")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                else -> if (c < ' ') append(String.format(Locale.ROOT, "\\u%04x", c.code)) else append(c)
            }
            append('"')
        }

        private fun post(url: String, headers: Map<String, String>, body: ByteArray): Pair<Int, String> {
            val conn = URL(url).openConnection() as HttpURLConnection
            conn.requestMethod = "POST"
            conn.doOutput = true
            conn.connectTimeout = 10_000
            conn.readTimeout = 30_000
            headers.forEach(conn::setRequestProperty)
            conn.outputStream.use { it.write(body) }
            val code = conn.responseCode
            val text = (if (code < 400) conn.inputStream else conn.errorStream)?.bufferedReader()?.readText() ?: ""
            return code to text
        }
    }
}
