package net.resqnet.sos

import net.resqnet.mesh.Bundle
import net.resqnet.mesh.Priority
import net.resqnet.mesh.Reassembler
import net.resqnet.mesh.Wire
import net.resqnet.sos.ble.WriteFrames
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WriteFramesTest {
    private val bundle = Bundle(
        "m-1", Priority.P0, "2026-12-29T10:00:00Z", 19.07, 72.87, "medical", "node-a",
        text = "x".repeat(600), createdAtMs = 1_800_000_000_000L,
    )
    private val bytes = Wire.encodeBundleBytes(bundle)

    @Test fun singleWriteIsFinal() {
        val chunks = Wire.chunk(bytes, 517)
        assertEquals(if (bytes.size <= 512) 1 else 2, chunks.size)
        val small = Wire.chunk(Wire.encodeBundleBytes(bundle.copy(text = null)), 517)
        assertEquals(1, small.size)
        assertTrue(WriteFrames.isFinal(small[0]))
    }

    @Test fun onlyTheLastChunkIsFinal() {
        val chunks = Wire.chunk(bytes, 23) // default MTU: 20-byte writes
        assertTrue(chunks.size > 2)
        chunks.dropLast(1).forEach { assertFalse(WriteFrames.isFinal(it)) }
        assertTrue(WriteFrames.isFinal(chunks.last()))

        val r = Reassembler()
        chunks.dropLast(1).forEach { assertNull(r.accept(it)) }
        assertArrayEquals(bytes, r.accept(chunks.last()))
        val decoded = Wire.decodeBundle(bytes)
        assertEquals(bundle.msgId, decoded.msgId)
        assertEquals(bundle.text, decoded.text)
    }

    @Test fun lostChunkMakesTheFinalWriteFail() {
        val chunks = Wire.chunk(bytes, 23)
        val r = Reassembler()
        chunks.filterIndexed { i, _ -> i != 1 }.forEach { assertNull(r.accept(it)) }
        // The server sees null for a final write and answers APP_ERROR_REFUSED instead of success.
        assertTrue(WriteFrames.isFinal(chunks.last()))
    }

    @Test fun garbageIsFinal() {
        assertTrue(WriteFrames.isFinal(ByteArray(0)))
        assertTrue(WriteFrames.isFinal(byteArrayOf(0, 1)))
        assertTrue(WriteFrames.isFinal(byteArrayOf(0, 5, 0, 3, 1)))
    }
}
