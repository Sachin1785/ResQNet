package net.resqnet.sos

import net.resqnet.mesh.Protocol
import net.resqnet.sos.settings.Ablations
import net.resqnet.sos.settings.ApiUrlRules
import net.resqnet.sos.settings.CredentialParser
import net.resqnet.sos.settings.DeviceCredentials
import net.resqnet.sos.settings.protocolConfigFor
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SettingsAndCredentialsTest {
    @Test fun parsesBackendRegistrationResponse() {
        val json = """{"success": true, "device_id": "phone-07", "secret": "Zx_9-abc"}"""
        assertEquals(DeviceCredentials("phone-07", "Zx_9-abc"), CredentialParser.parse(json))
    }

    @Test fun parsesLinkAndPlainForms() {
        assertEquals(DeviceCredentials("p1", "s/+="), CredentialParser.parse("resqnet://device?id=p1&secret=s%2F%2B%3D"))
        assertEquals(DeviceCredentials("p2", "sec"), CredentialParser.parse("resqnet://device?device_id=p2&secret=sec"))
        assertEquals(DeviceCredentials("p3", "abc"), CredentialParser.parse("p3:abc"))
        assertEquals(DeviceCredentials("p4", "xyz"), CredentialParser.parse("  p4\n xyz \n"))
    }

    @Test fun rejectsIncompleteCredentials() {
        assertNull(CredentialParser.parse(""))
        assertNull(CredentialParser.parse("""{"device_id":"x"}"""))
        assertNull(CredentialParser.parse("only-one-token"))
        assertNull(CredentialParser.valid("has space", "s"))
    }

    @Test fun secretIsNotPrinted() {
        assertFalse(DeviceCredentials("id", "topsecret").toString().contains("topsecret"))
    }

    @Test fun apiUrlRules() {
        assertNull(ApiUrlRules.validate("https://api.example.org/api", allowCleartext = false))
        assertNotNull(ApiUrlRules.validate("http://10.0.2.2:5000/api", allowCleartext = false))
        assertNull(ApiUrlRules.validate("http://10.0.2.2:5000/api", allowCleartext = true))
        assertNotNull(ApiUrlRules.validate("ftp://x", allowCleartext = true))
        assertNotNull(ApiUrlRules.validate("https:///api", allowCleartext = true))
        assertEquals("https://h/api", ApiUrlRules.normalize(" https://h/api/ "))
    }

    @Test fun protocolConfigCarriesProtocolAndSwitches() {
        val all = protocolConfigFor(Protocol.RESQNET, Ablations())
        assertEquals(Protocol.RESQNET, all.protocol)
        assertTrue(all.priorities && all.copyBudgetOn && all.gatewayScoreOn && all.priorityBuffer)
        assertTrue(all.batteryRoles && all.adaptiveDensity && all.dutyCycleOn && all.acks)

        val off = protocolConfigFor(Protocol.SPRAY_WAIT, Ablations(gatewayScore = false, dutyCycle = false, acks = false))
        assertEquals(Protocol.SPRAY_WAIT, off.protocol)
        assertFalse(off.gatewayScoreOn)
        assertFalse(off.dutyCycleOn)
        assertFalse(off.acks)
        assertTrue(off.priorities)
        assertEquals(200, off.bufferCapacity) // section 2 default kept
    }
}
