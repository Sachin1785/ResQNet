package net.resqnet.sos

import net.resqnet.mesh.FieldEvent
import net.resqnet.mesh.Priority
import net.resqnet.mesh.Protocol
import net.resqnet.sos.fieldlog.FieldLogText
import net.resqnet.sos.fieldlog.FieldLogger
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class FieldLogTest {
    @get:Rule val tmp = TemporaryFolder()

    private fun logger(dir: java.io.File) = FieldLogger(
        dir = dir,
        node = { "node-a" },
        nodeTag = { "abc123" },
        protocol = { Protocol.SPRAY_WAIT },
        battery = { 0.5 },
        clockMs = { 1_700_000_000_000L },
    )

    @Test fun writesSpecColumnsAndRows() {
        val dir = tmp.newFolder("logs")
        val log = logger(dir).apply {
            enabled = true
            session = "t1 resqnet/10 phones"
        }
        log.log(FieldEvent.CREATED, msgId = "m-1", priority = Priority.P0, detail = FieldLogText.detail("type" to "medical", "ttl" to 12))
        log.log(FieldEvent.SENT, peer = "node-b", msgId = "m-1", priority = Priority.P0, bytes = 412, rssi = -67, detail = "note, with comma")
        log.log(FieldEvent.BATTERY)
        log.flush()

        val file = log.currentFile()
        assertEquals("t1_resqnet_10_phones_abc123.csv", file.name)
        val lines = file.readLines()
        assertEquals("ts_ms,node,event,peer,msg_id,priority,bytes,rssi,battery,protocol,detail", lines[0])
        assertEquals(4, lines.size)
        assertEquals("1700000000000,node-a,created,,m-1,P0,,,0.500,spray_wait,type=medical;ttl=12", lines[1])
        assertEquals("1700000000000,node-a,sent,node-b,m-1,P0,412,-67,0.500,spray_wait,\"note, with comma\"", lines[2])
        assertEquals("1700000000000,node-a,battery,,,,,,0.500,spray_wait,", lines[3])
    }

    @Test fun appendsWithoutSecondHeader() {
        val dir = tmp.newFolder("logs2")
        logger(dir).apply { enabled = true }.also { it.log(FieldEvent.BATTERY); it.flush() }
        logger(dir).apply { enabled = true }.also { it.log(FieldEvent.BATTERY); it.flush() }
        val lines = dir.listFiles()!!.single().readLines()
        assertEquals(3, lines.size)
        assertEquals(1, lines.count { it.startsWith("ts_ms") })
    }

    @Test fun disabledLoggerWritesNothing() {
        val dir = tmp.newFolder("logs3")
        val log = logger(dir)
        log.log(FieldEvent.CREATED, msgId = "x")
        log.flush()
        assertTrue(log.files().isEmpty())
        assertFalse(log.currentFile().exists())
    }

    @Test fun detailAndLabelHelpers() {
        assertEquals("a=1;c=x,y", FieldLogText.detail("a" to 1, "b" to null, "c" to "x;y"))
        assertEquals("trial", FieldLogText.safeLabel("  "))
        assertEquals("t3-resqnet_10", FieldLogText.safeLabel("t3-resqnet 10"))
    }
}
