package net.resqnet.mesh

import java.math.BigDecimal
import java.util.Base64
import java.util.Locale
import java.util.UUID
import kotlin.math.min
import kotlin.math.roundToInt

/** Malformed wire data (bad JSON, missing required field, bad chunk header). */
class WireFormatException(message: String, cause: Throwable? = null) : IllegalArgumentException(message, cause)

/**
 * Phone-to-phone wire format of SOS_MESH_PROTOCOL_V2 section 5. Dependency-free JSON.
 *
 * Decoders ignore unknown fields, accept escaped strings (`\uXXXX`, surrogate pairs) and numbers sent as
 * strings, and throw [WireFormatException] on malformed input.
 */
object Wire {
    const val VERSION: Int = 2

    val SERVICE_UUID: UUID = UUID.fromString("7e57a000-5e50-4d65-8a00-000000000001")
    val HELLO_UUID: UUID = UUID.fromString("7e57a000-5e50-4d65-8a00-000000000002")
    val BUNDLE_UUID: UUID = UUID.fromString("7e57a000-5e50-4d65-8a00-000000000003")
    val ACKS_UUID: UUID = UUID.fromString("7e57a000-5e50-4d65-8a00-000000000004")

    /** ATT write header (opcode + handle). A write carries at most `MTU - 3` bytes. */
    const val ATT_OVERHEAD: Int = 3
    /** `[seq_hi, seq_lo, total_hi, total_lo]`. */
    const val CHUNK_HEADER: Int = 4
    /** Max attribute value length in the Bluetooth Core spec; Android refuses longer writes even at MTU 517. */
    const val MAX_ATTRIBUTE_LENGTH: Int = 512

    /** Spec section 5 limits. */
    const val HELLO_DELIVERED_MAX: Int = 64
    const val ACKS_MAX: Int = 256

    // ------------------------------------------------------------------ Hello

    /**
     * `{"v":2,"node":..,"battery":..,"gateway":..,"role":"NORMAL|LOW_BATTERY","gw_score":..,
     *   "offer":{"bits":..,"hashes":..,"b64":..},"delivered":[..],"protocol":"resqnet|..."}`.
     * At most [maxDelivered] ids of `recentDelivered` are written.
     */
    fun encodeHello(h: Hello, maxDelivered: Int = HELLO_DELIVERED_MAX): String = buildString {
        append("{\"v\":").append(VERSION)
        append(",\"node\":").append(jsonString(h.nodeId))
        append(",\"battery\":").append(jsonNumber(h.battery))
        append(",\"gateway\":").append(h.isGateway)
        append(",\"role\":").append(jsonString(if (h.lowBattery) "LOW_BATTERY" else "NORMAL"))
        append(",\"gw_score\":").append(jsonNumber(h.gwScore))
        append(",\"offer\":{\"bits\":").append(h.offer.bits)
        append(",\"hashes\":").append(h.offer.hashes)
        append(",\"b64\":").append(jsonString(Base64.getEncoder().encodeToString(h.offer.toBytes())))
        append("},\"delivered\":")
        appendStringArray(this, h.recentDelivered.take(maxOf(0, maxDelivered)))
        append(",\"protocol\":").append(jsonString(h.protocol.wireName))
        append('}')
    }

    fun encodeHelloBytes(h: Hello, maxDelivered: Int = HELLO_DELIVERED_MAX): ByteArray =
        encodeHello(h, maxDelivered).toByteArray(Charsets.UTF_8)

    /**
     * Hello bytes no longer than [maxBytes] (default 512, the largest attribute value a GATT read can
     * return): drops the oldest delivered ids until it fits. The offer is never cut; if even the Hello
     * without delivered ids is too long, that version is returned and the caller must chunk it.
     */
    fun encodeHelloFitting(h: Hello, maxBytes: Int = MAX_ATTRIBUTE_LENGTH, maxDelivered: Int = HELLO_DELIVERED_MAX): ByteArray {
        var n = min(maxDelivered, h.recentDelivered.size)
        while (true) {
            val bytes = encodeHelloBytes(h, n)
            if (bytes.size <= maxBytes || n == 0) return bytes
            n = if (n > 8) n * 3 / 4 else n - 1
        }
    }

    fun decodeHello(bytes: ByteArray): Hello = decodeHello(String(bytes, Charsets.UTF_8))

    fun decodeHello(json: String): Hello {
        val o = parseObject(json, "Hello")
        val node = o.str("node") ?: throw WireFormatException("Hello: missing node")
        val gateway = o.bool("gateway") ?: false
        val role = o.str("role")?.trim()?.uppercase(Locale.ROOT)
        val offer = asObject(o["offer"])?.let { decodeOffer(it) } ?: OfferHash(64, 1)
        val protocolName = o.str("protocol")
        return Hello(
            nodeId = node,
            battery = (o.num("battery") ?: 1.0).coerceIn(0.0, 1.0),
            isGateway = gateway,
            lowBattery = role == "LOW_BATTERY" || role == "LOW",
            gwScore = (o.num("gw_score") ?: if (gateway) 1.0 else 0.0).coerceIn(0.0, 1.0),
            offer = offer,
            recentDelivered = stringList(o["delivered"]),
            protocol = protocolName?.let { Protocol.fromWire(it) } ?: Protocol.RESQNET,
        )
    }

    private fun decodeOffer(m: Map<String, Any?>): OfferHash? {
        val bits = (m["bits"].asLong() ?: return null).toInt()
        val hashes = (m["hashes"].asLong() ?: return null).toInt()
        if (bits <= 0 || hashes <= 0 || bits > MAX_OFFER_BITS || hashes > 64) return null
        val raw = (m["b64"] as? String)?.let {
            try {
                Base64.getDecoder().decode(it.trim())
            } catch (e: IllegalArgumentException) {
                throw WireFormatException("Hello: bad offer base64", e)
            }
        } ?: ByteArray(0)
        val needed = ((bits + 63) / 64) * 8
        return OfferHash.fromBytes(bits, hashes, if (raw.size >= needed) raw else raw.copyOf(needed))
    }

    private const val MAX_OFFER_BITS = 1 shl 20

    // ------------------------------------------------------------------ Bundle

    /**
     * One bundle: `msg_id, priority, origin_device, origin_ts, created_at (seconds, ms precision), lat, lng,
     * type, severity?, text?, hop_count, ttl, copies`. For a [Transfer] encode [Transfer.outgoing] (or use
     * [encodeTransfer]) so `copies` is the budget given to the receiver.
     */
    fun encodeBundle(b: Bundle): String = buildString {
        append("{\"msg_id\":").append(jsonString(b.msgId))
        append(",\"priority\":").append(jsonString(b.priority.name))
        append(",\"origin_device\":").append(jsonString(b.originDeviceId))
        append(",\"origin_ts\":").append(jsonString(b.originTs))
        append(",\"created_at\":").append(BigDecimal.valueOf(b.createdAtMs, 3).stripTrailingZeros().toPlainString())
        append(",\"lat\":").append(jsonNumber(b.lat))
        append(",\"lng\":").append(jsonNumber(b.lng))
        append(",\"type\":").append(jsonString(b.type))
        b.severity?.let { append(",\"severity\":").append(jsonString(it)) }
        b.text?.let { append(",\"text\":").append(jsonString(it)) }
        append(",\"hop_count\":").append(b.hopCount)
        append(",\"ttl\":").append(b.ttl)
        append(",\"copies\":").append(b.copies)
        append('}')
    }

    fun encodeBundleBytes(b: Bundle): ByteArray = encodeBundle(b).toByteArray(Charsets.UTF_8)

    /** Bytes to write on the BUNDLE characteristic for [t] (before [chunk]). */
    fun encodeTransfer(t: Transfer): ByteArray = encodeBundleBytes(t.outgoing)

    fun decodeBundle(bytes: ByteArray): Bundle = decodeBundle(String(bytes, Charsets.UTF_8))

    /**
     * Decode one bundle. Required: `msg_id`, `origin_ts`, `lat`, `lng`. Defaults: priority P0, type
     * "other", origin_device "" (also read from `origin_device_id`), hop_count 0, ttl = priority TTL,
     * copies 1, created_at = now (only if absent; relays always send it).
     */
    fun decodeBundle(json: String): Bundle {
        val o = parseObject(json, "Bundle")
        val msgId = o.str("msg_id") ?: throw WireFormatException("Bundle: missing msg_id")
        val priorityName = o.str("priority")
        val priority = if (priorityName == null) Priority.P0 else
            Priority.entries.firstOrNull { it.name.equals(priorityName.trim(), ignoreCase = true) }
                ?: throw WireFormatException("Bundle: unknown priority '$priorityName'")
        val originTs = o.str("origin_ts") ?: throw WireFormatException("Bundle: missing origin_ts")
        val lat = o.num("lat") ?: throw WireFormatException("Bundle: missing lat")
        val lng = o.num("lng") ?: throw WireFormatException("Bundle: missing lng")
        val createdAtMs = o["created_at"].let { v ->
            when (v) {
                is Long -> v * 1000L
                is Number -> Math.round(v.toDouble() * 1000.0)
                is String -> v.trim().toBigDecimalOrNull()?.movePointRight(3)?.toLong()
                else -> null
            }
        } ?: System.currentTimeMillis()
        return Bundle(
            msgId = msgId,
            priority = priority,
            originTs = originTs,
            lat = lat,
            lng = lng,
            type = o.str("type") ?: "other",
            originDeviceId = o.str("origin_device") ?: o.str("origin_device_id") ?: "",
            text = o.str("text"),
            severity = o.str("severity"),
            hopCount = o.num("hop_count")?.toInt() ?: 0,
            ttl = o.num("ttl")?.toInt() ?: priority.ttlHops,
            createdAtMs = createdAtMs,
            copies = o.num("copies")?.toInt() ?: 1,
        )
    }

    // ------------------------------------------------------------------ ACKS

    /** ACKS characteristic: JSON list of up to [max] ids. */
    fun encodeAcks(ids: List<String>, max: Int = ACKS_MAX): String =
        StringBuilder().also { appendStringArray(it, ids.take(maxOf(0, max))) }.toString()

    fun encodeAcksBytes(ids: List<String>, max: Int = ACKS_MAX): ByteArray = encodeAcks(ids, max).toByteArray(Charsets.UTF_8)

    /** ACKS bytes no longer than [maxBytes]: keeps the most recent ids (the list is most recent first) that fit. */
    fun encodeAcksFitting(ids: List<String>, maxBytes: Int = MAX_ATTRIBUTE_LENGTH, max: Int = ACKS_MAX): ByteArray {
        val sb = StringBuilder("[")
        var bytes = 2 // brackets
        for (id in ids.take(maxOf(0, max))) {
            val item = jsonString(id)
            val cost = item.toByteArray(Charsets.UTF_8).size + (if (sb.length > 1) 1 else 0)
            if (bytes + cost > maxBytes) break
            if (sb.length > 1) sb.append(',')
            sb.append(item)
            bytes += cost
        }
        return sb.append(']').toString().toByteArray(Charsets.UTF_8)
    }

    fun decodeAcks(bytes: ByteArray): List<String> = decodeAcks(String(bytes, Charsets.UTF_8))

    /** Accepts a JSON list of ids, or an object with a `delivered` or `acks` list. */
    fun decodeAcks(json: String): List<String> {
        val v = parseJson(json)
        if (v is List<*>) return stringList(v)
        val o = asObject(v) ?: throw WireFormatException("ACKS: expected a list")
        return stringList(o["delivered"] ?: o["acks"])
    }

    // ------------------------------------------------------------------ GATT chunking

    /** Bytes one ATT write can carry at [mtu]: `min(mtu - 3, 512)`. */
    fun maxWritePayload(mtu: Int): Int = min(mtu - ATT_OVERHEAD, MAX_ATTRIBUTE_LENGTH)

    /**
     * Split [bytes] for writing at [mtu]. A message that fits in one write ([maxWritePayload]) is sent as
     * is (no header). Larger messages become chunks of `[seq_hi, seq_lo, total_hi, total_lo] + payload`,
     * `seq` counting from 0 to `total - 1`. Feed the receiver side to a [Reassembler].
     */
    fun chunk(bytes: ByteArray, mtu: Int): List<ByteArray> {
        val max = maxWritePayload(mtu)
        require(max > CHUNK_HEADER) { "MTU $mtu too small" }
        if (bytes.size <= max) return listOf(bytes)
        val per = max - CHUNK_HEADER
        val total = (bytes.size + per - 1) / per
        require(total <= 0xFFFF) { "message too large: ${bytes.size} bytes" }
        return (0 until total).map { seq ->
            val from = seq * per
            val to = min(bytes.size, from + per)
            ByteArray(CHUNK_HEADER + (to - from)).also { out ->
                out[0] = (seq ushr 8).toByte()
                out[1] = seq.toByte()
                out[2] = (total ushr 8).toByte()
                out[3] = total.toByte()
                bytes.copyInto(out, CHUNK_HEADER, from, to)
            }
        }
    }

    // ------------------------------------------------------------------ helpers

    private fun parseObject(json: String, what: String): Map<String, Any?> =
        asObject(parseJson(json)) ?: throw WireFormatException("$what: expected a JSON object")

    /** The parser only produces maps with String keys. */
    @Suppress("UNCHECKED_CAST")
    private fun asObject(v: Any?): Map<String, Any?>? = if (v is Map<*, *>) v as Map<String, Any?> else null

    private fun stringList(v: Any?): List<String> = (v as? List<*>)?.mapNotNull { e ->
        when (e) {
            is String -> e
            is Long -> e.toString()
            else -> null
        }
    } ?: emptyList()

    private fun appendStringArray(sb: StringBuilder, items: List<String>) {
        sb.append('[')
        items.forEachIndexed { i, s ->
            if (i > 0) sb.append(',')
            sb.append(jsonString(s))
        }
        sb.append(']')
    }

    private fun Map<String, Any?>.str(key: String): String? = when (val v = this[key]) {
        is String -> v
        is Long -> v.toString()
        is Double -> v.toString()
        is Boolean -> v.toString()
        else -> null
    }

    private fun Map<String, Any?>.num(key: String): Double? = this[key].asDouble()

    private fun Map<String, Any?>.bool(key: String): Boolean? = when (val v = this[key]) {
        is Boolean -> v
        is Number -> v.toDouble() != 0.0
        is String -> v.trim().lowercase(Locale.ROOT).let { if (it == "true" || it == "1") true else if (it == "false" || it == "0") false else null }
        else -> null
    }

    private fun Any?.asDouble(): Double? = when (this) {
        is Number -> toDouble()
        is String -> trim().toDoubleOrNull()
        else -> null
    }

    private fun Any?.asLong(): Long? = when (this) {
        is Long -> this
        is Number -> toDouble().let { if (it.isFinite()) it.toLong() else null }
        is String -> trim().toLongOrNull()
        else -> null
    }
}

/**
 * Receiver side of [Wire.chunk], one instance per remote device. [accept] returns the complete message
 * when the last chunk arrives, else null. An unchunked write (first byte `{` or `[`) is returned
 * immediately. Chunks may arrive out of order; a repeated `seq 0` after it was already seen, or a different
 * `total`, starts a new message. Malformed headers reset the state.
 */
class Reassembler(private val maxChunks: Int = 4096) {
    private var total = -1
    private var parts: Array<ByteArray?> = emptyArray()
    private var received = 0

    @Synchronized
    fun accept(fragment: ByteArray): ByteArray? {
        if (fragment.isEmpty()) return null
        val first = fragment[0].toInt() and 0xff
        if (first == '{'.code || first == '['.code) {
            reset()
            return fragment
        }
        if (fragment.size < Wire.CHUNK_HEADER) {
            reset()
            return null
        }
        val seq = ((fragment[0].toInt() and 0xff) shl 8) or (fragment[1].toInt() and 0xff)
        val tot = ((fragment[2].toInt() and 0xff) shl 8) or (fragment[3].toInt() and 0xff)
        if (tot == 0 || tot > maxChunks || seq >= tot) {
            reset()
            return null
        }
        if (tot != total || (seq == 0 && parts[0] != null)) {
            total = tot
            parts = arrayOfNulls(tot)
            received = 0
        }
        if (parts[seq] == null) {
            parts[seq] = fragment.copyOfRange(Wire.CHUNK_HEADER, fragment.size)
            received++
        }
        if (received < total) return null
        val size = parts.sumOf { it!!.size }
        val out = ByteArray(size)
        var pos = 0
        for (p in parts) {
            p!!.copyInto(out, pos)
            pos += p.size
        }
        reset()
        return out
    }

    @Synchronized
    fun reset() {
        total = -1
        parts = emptyArray()
        received = 0
    }
}

/**
 * The 8-byte BLE advertisement service data of section 5:
 * `[version=2, flags, battery_pct, gw_score*255, bundle_count (cap 255), node_tag (3 bytes)]`,
 * flags bit 0 = gateway, bit 1 = LOW_BATTERY, bit 2 = carrying P0.
 * Decoded `gwScore` is quantised to 1/255.
 */
data class Advertisement(
    val isGateway: Boolean,
    val lowBattery: Boolean,
    val carryingP0: Boolean,
    val batteryPct: Int,
    val gwScore: Double,
    val bundleCount: Int,
    val nodeTag: Int,
    val version: Int = Wire.VERSION,
) {
    fun encode(): ByteArray {
        var flags = 0
        if (isGateway) flags = flags or 0x01
        if (lowBattery) flags = flags or 0x02
        if (carryingP0) flags = flags or 0x04
        return byteArrayOf(
            version.toByte(),
            flags.toByte(),
            batteryPct.coerceIn(0, 100).toByte(),
            (gwScore.coerceIn(0.0, 1.0) * 255.0).roundToInt().coerceIn(0, 255).toByte(),
            bundleCount.coerceIn(0, 255).toByte(),
            (nodeTag ushr 16).toByte(),
            (nodeTag ushr 8).toByte(),
            nodeTag.toByte(),
        )
    }

    /** [nodeTag] as 6 hex digits. */
    val nodeTagHex: String get() = String.format(Locale.ROOT, "%06x", nodeTag and 0xFFFFFF)

    companion object {
        const val SIZE: Int = 8

        /** Decode service data; null if shorter than 8 bytes or not version 2. Extra bytes are ignored. */
        fun decode(bytes: ByteArray?): Advertisement? {
            if (bytes == null || bytes.size < SIZE) return null
            val version = bytes[0].toInt() and 0xff
            if (version != Wire.VERSION) return null
            val flags = bytes[1].toInt() and 0xff
            return Advertisement(
                isGateway = (flags and 0x01) != 0,
                lowBattery = (flags and 0x02) != 0,
                carryingP0 = (flags and 0x04) != 0,
                batteryPct = (bytes[2].toInt() and 0xff).coerceAtMost(100),
                gwScore = (bytes[3].toInt() and 0xff) / 255.0,
                bundleCount = bytes[4].toInt() and 0xff,
                nodeTag = ((bytes[5].toInt() and 0xff) shl 16) or ((bytes[6].toInt() and 0xff) shl 8) or (bytes[7].toInt() and 0xff),
                version = version,
            )
        }

        /** 24-bit tag of a node id: the first 3 bytes of SHA-256(nodeId). */
        fun nodeTag(nodeId: String): Int {
            val h = java.security.MessageDigest.getInstance("SHA-256").digest(nodeId.toByteArray(Charsets.UTF_8))
            return ((h[0].toInt() and 0xff) shl 16) or ((h[1].toInt() and 0xff) shl 8) or (h[2].toInt() and 0xff)
        }

        /** Advertisement for this node from its [Hello] and store state. */
        fun of(hello: Hello, bundleCount: Int, carryingP0: Boolean): Advertisement = Advertisement(
            isGateway = hello.isGateway,
            lowBattery = hello.lowBattery,
            carryingP0 = carryingP0,
            batteryPct = (hello.battery * 100.0).roundToInt(),
            gwScore = hello.gwScore,
            bundleCount = bundleCount,
            nodeTag = nodeTag(hello.nodeId),
        )
    }
}

// ---------------------------------------------------------------------- minimal JSON

/** Parse one JSON document into Map (LinkedHashMap) / List / String / Long / Double / Boolean / null. */
internal fun parseJson(text: String): Any? = JsonReader(text).document()

/** JSON string literal with escaping of quotes, backslashes and control characters. Non-ASCII stays UTF-8. */
internal fun jsonString(s: String): String = buildString(s.length + 2) {
    append('"')
    for (c in s) when (c) {
        '"' -> append("\\\"")
        '\\' -> append("\\\\")
        '\n' -> append("\\n")
        '\r' -> append("\\r")
        '\t' -> append("\\t")
        '\b' -> append("\\b")
        '\u000C' -> append("\\f")
        '\u2028' -> append("\\u2028")
        '\u2029' -> append("\\u2029")
        else -> if (c < ' ') append(String.format(Locale.ROOT, "\\u%04x", c.code)) else append(c)
    }
    append('"')
}

/** JSON number; non-finite values become `null`. */
internal fun jsonNumber(d: Double): String = if (d.isFinite()) d.toString() else "null"

private class JsonReader(private val s: String) {
    private var i = 0
    private var depth = 0

    fun document(): Any? {
        val v = value()
        skipWs()
        if (i != s.length) fail("trailing characters")
        return v
    }

    private fun fail(msg: String): Nothing = throw WireFormatException("JSON: $msg at offset $i")

    private fun skipWs() {
        while (i < s.length && (s[i] == ' ' || s[i] == '\n' || s[i] == '\r' || s[i] == '\t' || s[i] == '\uFEFF')) i++
    }

    private fun value(): Any? {
        skipWs()
        if (i >= s.length) fail("unexpected end")
        return when (val c = s[i]) {
            '{' -> obj()
            '[' -> arr()
            '"' -> str()
            't' -> literal("true", true)
            'f' -> literal("false", false)
            'n' -> literal("null", null)
            else -> if (c == '-' || c in '0'..'9') num() else fail("unexpected '$c'")
        }
    }

    private fun literal(word: String, v: Any?): Any? {
        if (!s.startsWith(word, i)) fail("bad literal")
        i += word.length
        return v
    }

    private fun obj(): Map<String, Any?> {
        if (++depth > MAX_DEPTH) fail("nesting too deep")
        i++ // {
        val m = LinkedHashMap<String, Any?>()
        skipWs()
        if (i < s.length && s[i] == '}') {
            i++
            depth--
            return m
        }
        while (true) {
            skipWs()
            if (i >= s.length || s[i] != '"') fail("expected key")
            val k = str()
            skipWs()
            if (i >= s.length || s[i] != ':') fail("expected ':'")
            i++
            m[k] = value()
            skipWs()
            if (i >= s.length) fail("unterminated object")
            when (s[i++]) {
                ',' -> continue
                '}' -> break
                else -> {
                    i--
                    fail("expected ',' or '}'")
                }
            }
        }
        depth--
        return m
    }

    private fun arr(): List<Any?> {
        if (++depth > MAX_DEPTH) fail("nesting too deep")
        i++ // [
        val l = ArrayList<Any?>()
        skipWs()
        if (i < s.length && s[i] == ']') {
            i++
            depth--
            return l
        }
        while (true) {
            l += value()
            skipWs()
            if (i >= s.length) fail("unterminated array")
            when (s[i++]) {
                ',' -> continue
                ']' -> break
                else -> {
                    i--
                    fail("expected ',' or ']'")
                }
            }
        }
        depth--
        return l
    }

    private fun str(): String {
        i++ // opening quote
        val sb = StringBuilder()
        while (true) {
            if (i >= s.length) fail("unterminated string")
            val c = s[i++]
            when {
                c == '"' -> return sb.toString()
                c == '\\' -> {
                    if (i >= s.length) fail("bad escape")
                    when (val e = s[i++]) {
                        '"' -> sb.append('"')
                        '\\' -> sb.append('\\')
                        '/' -> sb.append('/')
                        'b' -> sb.append('\b')
                        'f' -> sb.append('\u000C')
                        'n' -> sb.append('\n')
                        'r' -> sb.append('\r')
                        't' -> sb.append('\t')
                        'u' -> {
                            if (i + 4 > s.length) fail("bad \\u escape")
                            val code = s.substring(i, i + 4).toIntOrNull(16) ?: fail("bad \\u escape")
                            sb.append(code.toChar())
                            i += 4
                        }
                        else -> fail("bad escape '\\$e'")
                    }
                }
                else -> sb.append(c)
            }
        }
    }

    private fun num(): Any {
        val start = i
        if (s[i] == '-') i++
        while (i < s.length && (s[i] in '0'..'9' || s[i] == '.' || s[i] == 'e' || s[i] == 'E' || s[i] == '+' || s[i] == '-')) i++
        val t = s.substring(start, i)
        val isInt = t.none { it == '.' || it == 'e' || it == 'E' }
        if (isInt) t.toLongOrNull()?.let { return it }
        return t.toDoubleOrNull() ?: fail("bad number '$t'")
    }

    companion object {
        const val MAX_DEPTH = 64
    }
}
