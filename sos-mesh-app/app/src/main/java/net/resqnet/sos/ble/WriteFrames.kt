package net.resqnet.sos.ble

import net.resqnet.mesh.Wire

/** Classifies one BUNDLE write as framed by mesh-core [Wire.chunk] (pure; unit-tested). */
object WriteFrames {
    /**
     * True if no further write belongs to this message: an unframed message (JSON starts with '{' or '['),
     * the last chunk (`seq == total - 1`), or a malformed fragment. Used by the GATT server: when the
     * mesh-core Reassembler returns null for a final write, the message was lost and the write is refused.
     */
    fun isFinal(fragment: ByteArray): Boolean {
        if (fragment.isEmpty()) return true
        val first = fragment[0].toInt() and 0xff
        if (first == '{'.code || first == '['.code) return true
        if (fragment.size < Wire.CHUNK_HEADER) return true
        val seq = ((fragment[0].toInt() and 0xff) shl 8) or (fragment[1].toInt() and 0xff)
        val total = ((fragment[2].toInt() and 0xff) shl 8) or (fragment[3].toInt() and 0xff)
        return total == 0 || seq >= total - 1
    }
}
