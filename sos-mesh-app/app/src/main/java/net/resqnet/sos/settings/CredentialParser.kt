package net.resqnet.sos.settings

import org.json.JSONObject
import java.net.URLDecoder

/** Gateway credentials issued by a dispatcher with POST /api/mesh/devices. */
data class DeviceCredentials(val deviceId: String, val secret: String) {
    override fun toString(): String = "DeviceCredentials(deviceId=$deviceId, secret=***)"
}

/**
 * Parses credentials pasted from the dispatcher (or read from a QR code with any scanner app).
 * Accepted forms:
 *  - the JSON response of POST /api/mesh/devices: `{"success":true,"device_id":"..","secret":".."}`
 *  - `resqnet://device?id=<id>&secret=<secret>` (also `device_id=` instead of `id=`)
 *  - `<id>:<secret>` or two lines `<id>` / `<secret>`
 */
object CredentialParser {
    private const val MAX_LEN = 200

    fun parse(text: String): DeviceCredentials? {
        val t = text.trim()
        if (t.isEmpty()) return null
        return when {
            t.startsWith("{") -> fromJson(t)
            t.contains("://") || t.contains("secret=") -> fromUri(t)
            else -> fromPlain(t)
        }
    }

    private fun fromJson(t: String): DeviceCredentials? = try {
        val o = JSONObject(t)
        valid(o.optString("device_id", ""), o.optString("secret", ""))
    } catch (e: Exception) {
        null
    }

    private fun fromUri(t: String): DeviceCredentials? {
        val query = t.substringAfter('?', missingDelimiterValue = t)
        val params = query.split('&').mapNotNull { part ->
            val k = part.substringBefore('=', "")
            val v = part.substringAfter('=', "")
            if (k.isEmpty()) null else k.lowercase() to decode(v)
        }.toMap()
        return valid(params["id"] ?: params["device_id"] ?: "", params["secret"] ?: "")
    }

    private fun fromPlain(t: String): DeviceCredentials? {
        val lines = t.lines().map { it.trim() }.filter { it.isNotEmpty() }
        if (lines.size == 2) return valid(lines[0], lines[1])
        if (lines.size == 1 && lines[0].contains(':')) {
            return valid(lines[0].substringBefore(':'), lines[0].substringAfter(':'))
        }
        return null
    }

    private fun decode(v: String): String = try {
        URLDecoder.decode(v, "UTF-8")
    } catch (e: Exception) {
        v
    }

    /** Device ids and secrets are printable tokens without whitespace (backend uses token_urlsafe). */
    fun valid(id: String, secret: String): DeviceCredentials? {
        val i = id.trim()
        val s = secret.trim()
        if (i.isEmpty() || s.isEmpty() || i.length > MAX_LEN || s.length > MAX_LEN) return null
        if (i.any { it.isWhitespace() } || s.any { it.isWhitespace() }) return null
        return DeviceCredentials(i, s)
    }
}
