package net.resqnet.mesh

import java.util.Locale

/** Field-trial log events of SOS_MESH_PROTOCOL_V2 section 9. [csv] is the value of the `event` column. */
enum class FieldEvent(val csv: String) {
    CREATED("created"),
    CONTACT_START("contact_start"),
    CONTACT_END("contact_end"),
    HELLO("hello"),
    SENT("sent"),
    RECEIVED("received"),
    REJECTED("rejected"),
    EVICTED("evicted"),
    EXPIRED("expired"),
    UPLOADED("uploaded"),
    SERVER_ACK("server_ack"),
    ACK_MERGED("ack_merged"),
    BATTERY("battery");

    companion object {
        fun fromCsv(name: String): FieldEvent? = entries.firstOrNull { it.csv == name.trim().lowercase(Locale.ROOT) }

        /** Event for a bundle that left a store or was refused, by [DropReason]. */
        fun forDrop(reason: DropReason): FieldEvent = when (reason) {
            DropReason.EVICTED -> EVICTED
            DropReason.EXPIRED -> EXPIRED
            DropReason.REJECTED_FULL, DropReason.DUPLICATE, DropReason.DELIVERED -> REJECTED
        }
    }
}

/**
 * One row of the field log. Null columns are written empty.
 *
 * Conventions used by `scripts/analyze_field_logs.py`:
 * - `node` / `peer`: node ids (the same strings as [Hello.nodeId]).
 * - `bytes`: payload bytes sent or received (after JSON encoding, before chunking).
 * - `battery`: 0..1 of THIS node at the time of the event.
 * - `detail`: free text, e.g. drop reason (`rejected_full`, `duplicate`), server ack status, `copies=4`,
 *   or `contact_s=42` on `contact_end`.
 */
data class FieldLogEvent(
    val tsMs: Long,
    val node: String,
    val event: FieldEvent,
    val peer: String? = null,
    val msgId: String? = null,
    val priority: Priority? = null,
    val bytes: Int? = null,
    val rssi: Int? = null,
    val battery: Double? = null,
    val protocol: Protocol? = null,
    val detail: String? = null,
)

/** Where the app writes log events (a file per trial, rotated by the app). */
fun interface FieldLogSink {
    fun write(event: FieldLogEvent)
}

/** Sink that keeps events in memory (tests, or buffering before a flush). */
class MemoryFieldLogSink : FieldLogSink {
    private val items = ArrayList<FieldLogEvent>()

    val events: List<FieldLogEvent>
        @Synchronized get() = items.toList()

    @Synchronized override fun write(event: FieldLogEvent) {
        items += event
    }
}

/** Sink that formats rows into an [Appendable] (e.g. a FileWriter); writes the header first if [writeHeader]. */
class CsvFieldLogSink(private val out: Appendable, writeHeader: Boolean = true) : FieldLogSink {
    init {
        if (writeHeader) out.append(FieldLog.headerRow()).append('\n')
    }

    @Synchronized override fun write(event: FieldLogEvent) {
        out.append(FieldLog.row(event)).append('\n')
    }
}

/** CSV formatting for section 9 (RFC 4180 quoting; rows separated by `\n`). */
object FieldLog {
    val COLUMNS: List<String> = listOf("ts_ms", "node", "event", "peer", "msg_id", "priority", "bytes", "rssi", "battery", "protocol", "detail")

    fun headerRow(): String = COLUMNS.joinToString(",")

    /** One CSV row without the line terminator. */
    fun row(e: FieldLogEvent): String = listOf(
        e.tsMs.toString(),
        e.node,
        e.event.csv,
        e.peer ?: "",
        e.msgId ?: "",
        e.priority?.name ?: "",
        e.bytes?.toString() ?: "",
        e.rssi?.toString() ?: "",
        e.battery?.let { String.format(Locale.ROOT, "%.3f", it) } ?: "",
        e.protocol?.wireName ?: "",
        e.detail ?: "",
    ).joinToString(",") { field(it) }

    /** Quote a field if it contains a comma, quote, CR or LF, or starts/ends with a space; quotes are doubled. */
    fun field(s: String): String {
        val needs = s.any { it == ',' || it == '"' || it == '\n' || it == '\r' } ||
            (s.isNotEmpty() && (s.first() == ' ' || s.last() == ' '))
        return if (needs) "\"" + s.replace("\"", "\"\"") + "\"" else s
    }
}
