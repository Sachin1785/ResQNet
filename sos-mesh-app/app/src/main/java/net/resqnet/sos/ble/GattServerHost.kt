package net.resqnet.sos.ble

import android.annotation.SuppressLint
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothGattServer
import android.bluetooth.BluetoothGattServerCallback
import android.bluetooth.BluetoothGattService
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.content.Context
import android.util.Log
import net.resqnet.mesh.Reassembler
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

/**
 * GATT server exposing HELLO (read), BUNDLE (write with response) and ACKS (read) under the mesh
 * service (spec section 5).
 *
 * Reads: the handler returns values of at most 512 bytes (mesh-core Wire.encodeHelloFitting /
 * encodeAcksFitting). A read at offset 0 takes a snapshot; Read Blob requests (offset > 0, when the
 * value is longer than MTU - 1) are served from that snapshot so the client sees one consistent value.
 * Writes: mesh-core [Reassembler] per client (unframed single writes or 4-byte framed chunks); on the
 * complete message the bundle goes to [Handler.onBundle] and the response status of that last write
 * says whether it was stored (0) or refused ([BleUuids.APP_ERROR_REFUSED]).
 */
@SuppressLint("MissingPermission")
class GattServerHost(private val ctx: Context, private val handler: Handler) {
    interface Handler {
        fun helloPayload(): ByteArray
        fun acksPayload(): ByteArray
        fun onBundle(payload: ByteArray, device: BluetoothDevice): Boolean
        fun onClientConnected(device: BluetoothDevice) {}
        fun onClientDisconnected(device: BluetoothDevice) {}
        fun onError(message: String) {}
    }


    @Volatile private var server: BluetoothGattServer? = null
    private val mtus = ConcurrentHashMap<String, Int>()
    /** Addresses with a live link as seen by the server callback (also set when we connected to them as client). */
    private val connected: MutableSet<String> = ConcurrentHashMap.newKeySet()
    private val snapshots = HashMap<String, ByteArray>()
    private val reassemblers = HashMap<String, Reassembler>()

    val isOpen: Boolean get() = server != null

    @Synchronized
    fun open(): Boolean {
        if (server != null) return true
        val manager = ctx.getSystemService(BluetoothManager::class.java) ?: return false
        val s = try {
            manager.openGattServer(ctx, callback)
        } catch (e: SecurityException) {
            handler.onError("openGattServer: no permission")
            null
        } ?: return false
        val service = BluetoothGattService(BleUuids.SERVICE, BluetoothGattService.SERVICE_TYPE_PRIMARY)
        service.addCharacteristic(
            BluetoothGattCharacteristic(BleUuids.HELLO, BluetoothGattCharacteristic.PROPERTY_READ, BluetoothGattCharacteristic.PERMISSION_READ),
        )
        service.addCharacteristic(
            BluetoothGattCharacteristic(BleUuids.BUNDLE, BluetoothGattCharacteristic.PROPERTY_WRITE, BluetoothGattCharacteristic.PERMISSION_WRITE),
        )
        service.addCharacteristic(
            BluetoothGattCharacteristic(BleUuids.ACKS, BluetoothGattCharacteristic.PROPERTY_READ, BluetoothGattCharacteristic.PERMISSION_READ),
        )
        val added = try {
            s.addService(service)
        } catch (e: SecurityException) {
            false
        }
        if (!added) {
            handler.onError("GATT addService failed")
            try {
                s.close()
            } catch (_: Exception) {
            }
            return false
        }
        server = s
        return true
    }

    @Synchronized
    fun close() {
        val s = server ?: return
        server = null
        try {
            s.clearServices()
            s.close()
        } catch (e: Exception) {
            Log.w(TAG, "close", e)
        }
        mtus.clear()
        connected.clear()
        synchronized(snapshots) { snapshots.clear() }
        synchronized(reassemblers) { reassemblers.clear() }
    }

    /** After Bluetooth was switched off, the server handle is dead; forget it without calling into the stack. */
    @Synchronized
    fun onBluetoothOff() {
        server = null
        mtus.clear()
        connected.clear()
        synchronized(snapshots) { snapshots.clear() }
        synchronized(reassemblers) { reassemblers.clear() }
    }

    private fun respond(device: BluetoothDevice, requestId: Int, status: Int, offset: Int, value: ByteArray?) {
        try {
            server?.sendResponse(device, requestId, status, offset, value)
        } catch (e: Exception) {
            Log.w(TAG, "sendResponse", e)
        }
    }

    private fun forget(address: String) {
        mtus.remove(address)
        synchronized(snapshots) { snapshots.keys.removeAll { it.startsWith("$address|") } }
        synchronized(reassemblers) { reassemblers.remove(address) }
    }

    private fun readValue(address: String, uuid: UUID, offset: Int, payload: () -> ByteArray): ByteArray? {
        val key = "$address|$uuid"
        synchronized(snapshots) {
            val value = if (offset == 0) payload().also { snapshots[key] = it } else snapshots[key] ?: return null
            if (offset > value.size) return null
            return if (offset == 0) value else value.copyOfRange(offset, value.size)
        }
    }

    private val callback = object : BluetoothGattServerCallback() {
        override fun onConnectionStateChange(device: BluetoothDevice, status: Int, newState: Int) {
            when (newState) {
                BluetoothProfile.STATE_CONNECTED -> {
                    // Android also reports STATE_CONNECTED here when our own GATT client connects to a device that
                    // is already connected to us. Resetting then would drop a half-reassembled bundle from that peer.
                    if (connected.add(device.address)) {
                        forget(device.address)
                        handler.onClientConnected(device)
                    }
                }
                BluetoothProfile.STATE_DISCONNECTED -> {
                    connected.remove(device.address)
                    forget(device.address)
                    handler.onClientDisconnected(device)
                }
            }
        }

        override fun onMtuChanged(device: BluetoothDevice, mtu: Int) {
            mtus[device.address] = mtu
        }

        override fun onCharacteristicReadRequest(
            device: BluetoothDevice,
            requestId: Int,
            offset: Int,
            characteristic: BluetoothGattCharacteristic,
        ) {
            val source: (() -> ByteArray)? = when (characteristic.uuid) {
                BleUuids.HELLO -> handler::helloPayload
                BleUuids.ACKS -> handler::acksPayload
                else -> null
            }
            if (source == null) {
                respond(device, requestId, BluetoothGatt.GATT_READ_NOT_PERMITTED, offset, null)
                return
            }
            val value = try {
                readValue(device.address, characteristic.uuid, offset, source)
            } catch (e: Exception) {
                Log.w(TAG, "read ${characteristic.uuid}", e)
                handler.onError("read failed: ${e.javaClass.simpleName}")
                respond(device, requestId, BluetoothGatt.GATT_FAILURE, offset, null)
                return
            }
            if (value == null) {
                respond(device, requestId, BluetoothGatt.GATT_INVALID_OFFSET, offset, null)
            } else {
                respond(device, requestId, BluetoothGatt.GATT_SUCCESS, offset, value)
            }
        }

        override fun onCharacteristicWriteRequest(
            device: BluetoothDevice,
            requestId: Int,
            characteristic: BluetoothGattCharacteristic,
            preparedWrite: Boolean,
            responseNeeded: Boolean,
            offset: Int,
            value: ByteArray?,
        ) {
            if (characteristic.uuid != BleUuids.BUNDLE || preparedWrite || offset != 0 || value == null) {
                if (responseNeeded) respond(device, requestId, BluetoothGatt.GATT_REQUEST_NOT_SUPPORTED, offset, null)
                return
            }
            val message = synchronized(reassemblers) {
                reassemblers.getOrPut(device.address) { Reassembler() }.accept(value)
            }
            val status = if (message == null) {
                // More chunks to come, unless this was the last chunk (or garbage): then the message is lost
                // and the client must not count the bundle as stored.
                if (WriteFrames.isFinal(value)) BleUuids.APP_ERROR_REFUSED else BluetoothGatt.GATT_SUCCESS
            } else {
                val stored = try {
                    handler.onBundle(message, device)
                } catch (e: Exception) {
                    Log.w(TAG, "onBundle", e)
                    false
                }
                if (stored) BluetoothGatt.GATT_SUCCESS else BleUuids.APP_ERROR_REFUSED
            }
            if (responseNeeded) respond(device, requestId, status, 0, value)
        }

        override fun onExecuteWrite(device: BluetoothDevice, requestId: Int, execute: Boolean) {
            // Prepared (long) writes are not used: the client frames bundles itself.
            respond(device, requestId, BluetoothGatt.GATT_REQUEST_NOT_SUPPORTED, 0, null)
        }
    }

    private companion object {
        const val TAG = "GattServerHost"
    }
}
