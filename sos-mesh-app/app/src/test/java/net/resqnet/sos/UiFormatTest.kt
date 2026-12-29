package net.resqnet.sos

import net.resqnet.sos.data.BundleEntity
import net.resqnet.sos.ui.UiFormat
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class UiFormatTest {
    @Test fun ago() {
        assertEquals("never", UiFormat.ago(0, 1_000))
        assertEquals("just now", UiFormat.ago(10_000, 12_000))
        assertEquals("30s ago", UiFormat.ago(0 + 1, 30_001))
        assertEquals("2 min ago", UiFormat.ago(1, 120_001))
        assertEquals("3 h ago", UiFormat.ago(1, 3 * 3_600_000L + 1))
    }

    @Test fun deliveryLabelsUseTheThreeTiers() {
        assertTrue(UiFormat.deliveryLabel(BundleEntity.STATE_DELIVERED, null, own = true).startsWith("GATEWAY"))
        assertTrue(UiFormat.deliveryLabel(BundleEntity.STATE_CARRIED, "GATEWAY", own = false).startsWith("GATEWAY"))
        assertTrue(UiFormat.deliveryLabel(BundleEntity.STATE_CARRIED, "RECEIPT", own = true).startsWith("RECEIPT"))
        assertTrue(UiFormat.deliveryLabel(BundleEntity.STATE_HANDED_OFF, "LOCAL_RELAY", own = true).startsWith("LOCAL_RELAY"))
        assertTrue(UiFormat.deliveryLabel(BundleEntity.STATE_CARRIED, null, own = true).startsWith("Waiting"))
        assertTrue(UiFormat.deliveryLabel(BundleEntity.STATE_EXPIRED, "LOCAL_RELAY", own = true).startsWith("Expired"))
    }
}
