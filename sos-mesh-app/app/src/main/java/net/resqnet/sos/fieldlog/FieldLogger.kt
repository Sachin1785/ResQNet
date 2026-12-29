package net.resqnet.sos.fieldlog

import android.util.Log
import net.resqnet.mesh.FieldEvent
import net.resqnet.mesh.FieldLog
import net.resqnet.mesh.FieldLogEvent
import net.resqnet.mesh.FieldLogSink
import net.resqnet.mesh.Priority
import net.resqnet.mesh.Protocol
import java.io.BufferedWriter
import java.io.File
import java.io.FileOutputStream
import java.io.OutputStreamWriter
import java.util.concurrent.Callable
import java.util.concurrent.Executors

/**
 * Field-trial event log (spec section 9), formatted by mesh-core's [FieldLog] so the columns are the
 * ones `scripts/analyze_field_logs.py` reads. Off unless field-trial mode is on. One CSV file per
 * (session label, node tag): `files/fieldlogs/<session>_<nodeTag>.csv`, appended across restarts.
 * Rows are written on one background thread, so BLE binder threads never block on disk.
 */
class FieldLogger(
    private val dir: File,
    private val node: () -> String,
    private val nodeTag: () -> String,
    private val protocol: () -> Protocol,
    private val battery: () -> Double?,
    private val clockMs: () -> Long = System::currentTimeMillis,
) : FieldLogSink {
    @Volatile var enabled: Boolean = false
    @Volatile var session: String = "trial"
        set(value) {
            field = FieldLogText.safeLabel(value)
        }

    private val executor = Executors.newSingleThreadExecutor { r -> Thread(r, "field-log").apply { isDaemon = true } }
    private var writer: BufferedWriter? = null
    private var writerFile: File? = null

    fun log(
        event: FieldEvent,
        peer: String? = null,
        msgId: String? = null,
        priority: Priority? = null,
        bytes: Int? = null,
        rssi: Int? = null,
        detail: String? = null,
    ) {
        if (!enabled) return
        write(
            FieldLogEvent(
                tsMs = clockMs(), node = node(), event = event, peer = peer, msgId = msgId, priority = priority,
                bytes = bytes, rssi = rssi, battery = battery(), protocol = protocol(), detail = detail,
            ),
        )
    }

    /** [FieldLogSink]: queue one row (no-op when field-trial mode is off). */
    override fun write(event: FieldLogEvent) {
        if (!enabled) return
        val file = currentFile()
        executor.execute { append(file, event) }
    }

    fun currentFile(): File = File(dir, "${session}_${nodeTag()}.csv")

    fun files(): List<File> = dir.listFiles { f -> f.isFile && f.name.endsWith(".csv") }?.sortedBy { it.name } ?: emptyList()

    /** Deletes all CSV files (after they have been exported). */
    fun deleteAll() {
        executor.execute {
            closeWriter()
            files().forEach { it.delete() }
        }
    }

    /** Blocks until queued rows are on disk (call before exporting). */
    fun flush() {
        try {
            executor.submit(Callable { writer?.flush() }).get() // explicit Callable: submit(Runnable) / submit(Callable) overloads
        } catch (e: Exception) {
            Log.w(TAG, "flush failed", e)
        }
    }

    private fun append(file: File, event: FieldLogEvent) {
        try {
            if (writerFile != file || writer == null) {
                closeWriter()
                dir.mkdirs()
                val isNew = !file.exists() || file.length() == 0L
                writer = BufferedWriter(OutputStreamWriter(FileOutputStream(file, true), Charsets.UTF_8)).also {
                    if (isNew) {
                        it.write(FieldLog.headerRow())
                        it.write("\n")
                    }
                }
                writerFile = file
            }
            writer!!.apply {
                write(FieldLog.row(event))
                write("\n")
                flush() // low event rate; never lose the tail of a trial to a crash
            }
        } catch (e: Exception) {
            Log.w(TAG, "write failed", e)
            closeWriter()
        }
    }

    private fun closeWriter() {
        try {
            writer?.close()
        } catch (_: Exception) {
        }
        writer = null
        writerFile = null
    }

    private companion object {
        const val TAG = "FieldLogger"
    }
}
