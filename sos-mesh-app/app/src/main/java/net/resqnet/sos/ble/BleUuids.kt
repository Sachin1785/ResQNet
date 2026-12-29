package net.resqnet.sos.ble

import net.resqnet.mesh.Wire
import java.util.UUID

/** BLE identifiers (mesh-core [Wire], spec section 5) and the app's GATT limits. */
object BleUuids {
    val SERVICE: UUID = Wire.SERVICE_UUID
    val HELLO: UUID = Wire.HELLO_UUID
    val BUNDLE: UUID = Wire.BUNDLE_UUID
    val ACKS: UUID = Wire.ACKS_UUID

    /** MTU the client asks for. The peer may grant less; 23 is the floor. */
    const val TARGET_MTU = 517
    const val DEFAULT_MTU = 23

    /** ATT caps an attribute value at 512 bytes; HELLO and ACKS are encoded to fit (Wire.*Fitting). */
    const val MAX_ATTRIBUTE_BYTES = Wire.MAX_ATTRIBUTE_LENGTH

    /** ATT application error the server returns on the last BUNDLE write when it did not store the bundle. */
    const val APP_ERROR_REFUSED = 0x80
}
