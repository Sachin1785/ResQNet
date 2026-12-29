package net.resqnet.mesh

import kotlin.random.Random
import kotlin.test.Test
import kotlin.test.assertContentEquals
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue

class WireTest {
    private val weirdText = "आपातकाल 🚑 \"quoted\" back\\slash\nnew line\ttab \u0001 end / é"

    private fun bundle(text: String? = weirdText) = Bundle(
        msgId = "4b7c2f9e-1d2a-4c55-9f00-a1b2c3d4e5f6",
        priority = Priority.P1,
        originTs = "2026-12-03T10:00:00Z",
        lat = -33.8688197,
        lng = 151.2092955,
        type = "medical",
        originDeviceId = "phone \"7\"",
        text = text,
        severity = "critical",
        hopCount = 3,
        ttl = 6,
        createdAtMs = 1_796_376_000_123L,
        copies = 4,
    )

    @Test fun helloRoundTrip() {
        val h = Hello(
            nodeId = "node-\"A\"",
            battery = 0.73,
            isGateway = false,
            lowBattery = true,
            gwScore = 0.7552625,
            offer = OfferHash.of((1..150).map { "m$it" }),
            recentDelivered = listOf("d1", "id\"with\\quote", "ü-ñ"),
            protocol = Protocol.SPRAY_WAIT,
        )
        val json = Wire.encodeHello(h)
        assertTrue(json.contains("\"role\":\"LOW_BATTERY\""))
        assertTrue(json.contains("\"protocol\":\"spray_wait\""))
        assertTrue(json.startsWith("{\"v\":2,"))
        val back = Wire.decodeHello(Wire.encodeHelloBytes(h))
        assertEquals(h, back)
        assertTrue((1..150).all { back.offer.mightContain("m$it") })
    }

    @Test fun helloCapsDeliveredAt64() {
        val h = Hello("n", 1.0, true, false, 1.0, OfferHash.of(emptyList()), (1..100).map { "d$it" }, Protocol.RESQNET)
        assertEquals((1..64).map { "d$it" }, Wire.decodeHello(Wire.encodeHello(h)).recentDelivered)
    }

    @Test fun helloIgnoresUnknownFieldsAndDefaults() {
        val json = """ { "v": 3, "node": "n1", "extra": {"a": [1, 2.5e3, {"b": null}], "c": "x\"y"}, "gateway": true, "future": [] } """
        val h = Wire.decodeHello(json)
        assertEquals("n1", h.nodeId)
        assertTrue(h.isGateway)
        assertEquals(1.0, h.gwScore)
        assertEquals(1.0, h.battery)
        assertFalse(h.lowBattery)
        assertEquals(Protocol.RESQNET, h.protocol)
        assertTrue(h.recentDelivered.isEmpty())
        assertEquals(Protocol.FLOOD_HOP, Wire.decodeHello("""{"node":"n","protocol":"flood_hop","role":"normal"}""").protocol)
    }

    @Test fun bundleRoundTripWithUnicodeAndQuotes() {
        val b = bundle()
        val json = Wire.encodeBundle(b)
        assertTrue(json.contains("\"created_at\":1796376000.123"))
        assertTrue(json.contains("\"copies\":4"))
        val back = Wire.decodeBundle(Wire.encodeBundleBytes(b))
        assertEquals(b, back)
        assertEquals(b.payloadHash, back.payloadHash)
        val noText = bundle(text = null).copy(severity = null, createdAtMs = 1_796_376_000_000L)
        assertTrue(Wire.encodeBundle(noText).contains("\"created_at\":1796376000,"))
        assertEquals(noText, Wire.decodeBundle(Wire.encodeBundle(noText)))
    }

    @Test fun transferEncodesCopiesGiven() {
        val t = Transfer(bundle(), copiesGiven = 2, dropLocalAfter = false, copiesKept = 2)
        assertEquals(2, Wire.decodeBundle(Wire.encodeTransfer(t)).copies)
    }

    @Test fun bundleDecodeIsLenient() {
        val json = """{"msg_id":"m\u0031","priority":"p0","origin_ts":"t","lat":"19.07","lng":72.87,"origin_device_id":"dev",
            "text":"\ud83d\ude91\u00e9\/","created_at":1796376000,"unknown":{"deep":[[[]]]},"hop_count":2}"""
        val b = Wire.decodeBundle(json)
        assertEquals("m1", b.msgId)
        assertEquals(Priority.P0, b.priority)
        assertEquals(19.07, b.lat)
        assertEquals("dev", b.originDeviceId)
        assertEquals("🚑é/", b.text)
        assertEquals(1_796_376_000_000L, b.createdAtMs)
        assertEquals(2, b.hopCount)
        assertEquals(12, b.ttl)
        assertEquals(1, b.copies)
        assertEquals("other", b.type)
        assertNull(b.severity)
    }

    @Test fun malformedInputThrows() {
        assertFailsWith<WireFormatException> { Wire.decodeBundle("""{"priority":"P0","origin_ts":"t","lat":1,"lng":2}""") }
        assertFailsWith<WireFormatException> { Wire.decodeBundle("""{"msg_id":"x","origin_ts":"t","lat":1""") }
        assertFailsWith<WireFormatException> { Wire.decodeBundle("""{"msg_id":"x","priority":"P9","origin_ts":"t","lat":1,"lng":2}""") }
        assertFailsWith<WireFormatException> { Wire.decodeHello("[1,2]") }
        assertFailsWith<WireFormatException> { Wire.decodeHello("""{"node":"n"} trailing""") }
        assertFailsWith<WireFormatException> { Wire.decodeHello("""{"node":"bad \x escape"}""") }
    }

    @Test fun acksRoundTripAndCap() {
        val ids = (1..300).map { "id-$it" }
        assertEquals(ids.take(256), Wire.decodeAcks(Wire.encodeAcksBytes(ids)))
        assertEquals(listOf("a", "b"), Wire.decodeAcks("""{"delivered":["a","b"]}"""))
        assertTrue(Wire.decodeAcks("[]").isEmpty())
    }

    @Test fun fittingEncodersStayWithinOneAttribute() {
        val ids = (1..64).map { "4b7c2f9e-1d2a-4c55-9f00-${it.toString().padStart(12, '0')}" }
        val h = Hello("n", 0.5, false, false, 0.2, OfferHash.of((1..200).map { "m$it" }), ids, Protocol.RESQNET)
        assertTrue(Wire.encodeHelloBytes(h).size > 512)
        val fit = Wire.encodeHelloFitting(h)
        assertTrue(fit.size <= 512, "size ${fit.size}")
        val back = Wire.decodeHello(fit)
        assertEquals(h.offer, back.offer)
        assertEquals(ids.take(back.recentDelivered.size), back.recentDelivered)
        val acks = Wire.encodeAcksFitting((1..256).map { "id-$it" }, maxBytes = 100)
        assertTrue(acks.size <= 100)
        val list = Wire.decodeAcks(acks)
        assertEquals((1..list.size).map { "id-$it" }, list)
        assertTrue(list.isNotEmpty())
    }

    private fun bigMessage(): ByteArray = Wire.encodeBundleBytes(bundle(text = (weirdText + " ").repeat(25)))

    private fun roundTrip(mtu: Int, shuffle: Boolean) {
        val msg = bigMessage()
        val chunks = Wire.chunk(msg, mtu)
        val maxWrite = minOf(mtu - 3, 512)
        assertTrue(chunks.size > 1)
        assertTrue(chunks.all { it.size <= maxWrite }, "every write fits in MTU - 3 (and 512)")
        assertEquals(chunks.size, ((chunks[0][2].toInt() and 0xff) shl 8) or (chunks[0][3].toInt() and 0xff))
        assertEquals(0, chunks[0][0].toInt())
        assertEquals(0, chunks[0][1].toInt())
        val order = if (shuffle) chunks.shuffled(Random(7)) else chunks
        val r = Reassembler()
        var out: ByteArray? = null
        order.forEachIndexed { i, c ->
            val res = r.accept(c)
            if (i < order.size - 1) assertNull(res) else out = res
        }
        assertContentEquals(msg, out)
        assertEquals(bundle(text = (weirdText + " ").repeat(25)), Wire.decodeBundle(out!!))
    }

    @Test fun chunkAndReassembleAtMtu23() {
        roundTrip(23, shuffle = false)
        roundTrip(23, shuffle = true)
        assertEquals(16 + 4, Wire.chunk(bigMessage(), 23)[0].size)
    }

    @Test fun chunkAndReassembleAtMtu517() {
        roundTrip(517, shuffle = false)
        roundTrip(517, shuffle = true)
        assertEquals(512, Wire.chunk(bigMessage(), 517)[0].size)
    }

    @Test fun smallMessagesAreNotChunked() {
        val small = "{\"a\":1}".toByteArray()
        assertEquals(1, Wire.chunk(small, 23).size)
        assertContentEquals(small, Wire.chunk(small, 23)[0])
        assertContentEquals(small, Reassembler().accept(small))
        val exact = ByteArray(20) { '{'.code.toByte() }
        assertContentEquals(exact, Wire.chunk(exact, 23).single())
    }

    @Test fun reassemblerRestartsOnANewMessage() {
        val a = Wire.chunk(bigMessage(), 23)
        val r = Reassembler()
        r.accept(a[0])
        r.accept(a[1])
        // sender restarted: a fresh seq 0 begins a new message
        var out: ByteArray? = null
        a.forEach { out = r.accept(it) ?: out }
        assertContentEquals(bigMessage(), out)
        assertNull(r.accept(byteArrayOf(0, 5, 0, 2, 1)), "seq >= total is ignored")
    }

    @Test fun advertisementEncodeDecode() {
        val ad = Advertisement(isGateway = true, lowBattery = false, carryingP0 = true, batteryPct = 87, gwScore = 0.5, bundleCount = 300, nodeTag = 0xABCDEF)
        val bytes = ad.encode()
        assertContentEquals(byteArrayOf(2, 0b101, 87, 128.toByte(), 255.toByte(), 0xAB.toByte(), 0xCD.toByte(), 0xEF.toByte()), bytes)
        val back = Advertisement.decode(bytes)!!
        assertTrue(back.isGateway)
        assertFalse(back.lowBattery)
        assertTrue(back.carryingP0)
        assertEquals(87, back.batteryPct)
        assertEquals(128 / 255.0, back.gwScore, 1e-12)
        assertEquals(255, back.bundleCount)
        assertEquals(0xABCDEF, back.nodeTag)
        assertEquals("abcdef", back.nodeTagHex)
        assertNull(Advertisement.decode(bytes.copyOf(7)))
        assertNull(Advertisement.decode(bytes.copyOf().also { it[0] = 1 }))

        val tag = Advertisement.nodeTag("phone-1")
        assertEquals(tag, Advertisement.nodeTag("phone-1"))
        assertTrue(tag in 0..0xFFFFFF)
        val h = Hello("phone-1", 0.42, false, false, 0.3, OfferHash.of(emptyList()), emptyList(), Protocol.RESQNET)
        val fromHello = Advertisement.decode(Advertisement.of(h, bundleCount = 7, carryingP0 = false).encode())!!
        assertEquals(42, fromHello.batteryPct)
        assertEquals(tag, fromHello.nodeTag)
        assertEquals(7, fromHello.bundleCount)
    }

    @Test fun uuidsMatchSpec() {
        assertEquals("7e57a000-5e50-4d65-8a00-000000000001", Wire.SERVICE_UUID.toString())
        assertEquals("7e57a000-5e50-4d65-8a00-000000000003", Wire.BUNDLE_UUID.toString())
    }
}

class FieldLogTest {
    @Test fun headerMatchesSpec() {
        assertEquals("ts_ms,node,event,peer,msg_id,priority,bytes,rssi,battery,protocol,detail", FieldLog.headerRow())
    }

    @Test fun rowFormattingAndQuoting() {
        val e = FieldLogEvent(1_700_000_000_123L, "node,1", FieldEvent.SENT, "peer", "m1", Priority.P0, 312, -67, 0.5, Protocol.SPRAY_WAIT, "say \"hi\", ok\nline2")
        assertEquals("1700000000123,\"node,1\",sent,peer,m1,P0,312,-67,0.500,spray_wait,\"say \"\"hi\"\", ok\nline2\"", FieldLog.row(e))
        assertEquals("1000,n1,contact_start" + ",".repeat(8), FieldLog.row(FieldLogEvent(1000, "n1", FieldEvent.CONTACT_START)))
        assertEquals("\" padded\"", FieldLog.field(" padded"))
        assertEquals("plain", FieldLog.field("plain"))
    }

    @Test fun csvSinkWritesHeaderThenRows() {
        val sb = StringBuilder()
        val sink = CsvFieldLogSink(sb)
        sink.write(FieldLogEvent(1, "n", FieldEvent.BATTERY, battery = 0.25))
        assertEquals(FieldLog.headerRow() + "\n" + "1,n,battery,,,,,,0.250,,\n", sb.toString())
        val mem = MemoryFieldLogSink()
        mem.write(FieldLogEvent(2, "n", FieldEvent.EXPIRED))
        assertEquals(1, mem.events.size)
    }

    @Test fun eventNames() {
        assertEquals(13, FieldEvent.entries.size)
        assertEquals(FieldEvent.ACK_MERGED, FieldEvent.fromCsv("ack_merged"))
        assertEquals(FieldEvent.REJECTED, FieldEvent.forDrop(DropReason.REJECTED_FULL))
        assertEquals(FieldEvent.EVICTED, FieldEvent.forDrop(DropReason.EVICTED))
        assertEquals(FieldEvent.EXPIRED, FieldEvent.forDrop(DropReason.EXPIRED))
    }
}
