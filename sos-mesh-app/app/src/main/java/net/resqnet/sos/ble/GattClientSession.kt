package net.resqnet.sos.ble

import android.annotation.SuppressLint
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothGatt
import android.bluetooth.BluetoothGattCallback
import android.bluetooth.BluetoothGattCharacteristic
import android.bluetooth.BluetoothProfile
import android.bluetooth.BluetoothStatusCodes
import android.content.Context
import android.os.Build
import android.util.Log
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import net.resqnet.sos.mesh.PeerLink
import net.resqnet.sos.mesh.WriteResult
import net.resqnet.mesh.Wire
import java.io.Closeable
import java.util.UUID

class GattException(message: String) : Exception(message)

/**
 * One GATT client connection to a peer, as a suspend API over BluetoothGattCallback.
 * Android allows a single outstanding GATT operation per connection, so every operation goes
 * through [op] (mutex + deferred + timeout). A disconnect fails the pending operation at once.
 *
 * Sequence: connect (LE transport) -> request MTU 517 -> discover services -> [PeerLink] reads/writes.
 * Always [close] the session (it disconnects and releases the client interface).
 */
@SuppressLint("MissingPermission")
class GattClientSession(
    private val ctx: Context,
    private val device: BluetoothDevice,
    private val timeouts: Timeouts = Timeouts(),
) : PeerLink, Closeable {

    data class Timeouts(
        val connectMs: Long = 10_000,
        val mtuMs: Long = 5_000,
        val discoverMs: Long = 10_000,
        val readMs: Long = 5_000,
        val writeMs: Long = 5_000,
    )

    private class OpResult(val status: Int, val value: ByteArray? = null, val mtu: Int = 0)

    @Volatile private var gatt: BluetoothGatt? = null
    @Volatile private var pending: CompletableDeferred<OpResult>? = null
    @Volatile private var disconnected = false
    private val connected = CompletableDeferred<Unit>()
    private val opMutex = Mutex()
    private var hello: BluetoothGattCharacteristic? = null
    private var bundle: BluetoothGattCharacteristic? = null
    private var acks: BluetoothGattCharacteristic? = null

    /** Negotiated ATT MTU (23 until the peer agrees to more). */
    @Volatile var mtu: Int = BleUuids.DEFAULT_MTU
        private set

    /** Bytes moved over this session (payload + framing), for throughput logging. */
    @Volatile var bytesRead: Long = 0
        private set
    @Volatile var bytesWritten: Long = 0
        private set

    private val callback = object : BluetoothGattCallback() {
        override fun onConnectionStateChange(g: BluetoothGatt, status: Int, newState: Int) {
            if (newState == BluetoothProfile.STATE_CONNECTED && status == BluetoothGatt.GATT_SUCCESS) {
                connected.complete(Unit)
            } else if (newState == BluetoothProfile.STATE_DISCONNECTED || status != BluetoothGatt.GATT_SUCCESS) {
                disconnected = true
                val e = GattException("disconnected (status $status)")
                connected.completeExceptionally(e)
                pending?.completeExceptionally(e)
            }
        }

        override fun onMtuChanged(g: BluetoothGatt, mtu: Int, status: Int) {
            pending?.complete(OpResult(status, mtu = mtu))
        }

        override fun onServicesDiscovered(g: BluetoothGatt, status: Int) {
            pending?.complete(OpResult(status))
        }

        override fun onCharacteristicRead(g: BluetoothGatt, characteristic: BluetoothGattCharacteristic, value: ByteArray, status: Int) {
            pending?.complete(OpResult(status, value))
        }

        @Deprecated("Deprecated in Java")
        @Suppress("DEPRECATION")
        override fun onCharacteristicRead(g: BluetoothGatt, characteristic: BluetoothGattCharacteristic, status: Int) {
            // API 33+ calls the 4-argument variant above instead.
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
                pending?.complete(OpResult(status, characteristic.value))
            }
        }

        override fun onCharacteristicWrite(g: BluetoothGatt, characteristic: BluetoothGattCharacteristic, status: Int) {
            pending?.complete(OpResult(status))
        }
    }

    /** Connects, negotiates the MTU and finds the mesh service. Throws [GattException] on failure. */
    suspend fun open() {
        val g = try {
            device.connectGatt(ctx, false, callback, BluetoothDevice.TRANSPORT_LE)
        } catch (e: SecurityException) {
            throw GattException("no BLUETOOTH_CONNECT permission")
        } ?: throw GattException("connectGatt returned null")
        gatt = g
        // Timeouts become GattException, never CancellationException, so callers can tell them from cancellation.
        withTimeoutOrNull(timeouts.connectMs) { connected.await() } ?: throw GattException("connect timeout")
        try {
            g.requestConnectionPriority(BluetoothGatt.CONNECTION_PRIORITY_HIGH)
        } catch (_: Exception) {
        }
        mtu = try {
            val r = op(timeouts.mtuMs) { it.requestMtu(BleUuids.TARGET_MTU) }
            if (r.status == BluetoothGatt.GATT_SUCCESS && r.mtu >= BleUuids.DEFAULT_MTU) r.mtu else BleUuids.DEFAULT_MTU
        } catch (e: GattException) {
            if (disconnected) throw e
            BleUuids.DEFAULT_MTU // peer refused; carry on at 23
        }
        val d = op(timeouts.discoverMs) { it.discoverServices() }
        if (d.status != BluetoothGatt.GATT_SUCCESS) throw GattException("service discovery failed (status ${d.status})")
        val service = g.getService(BleUuids.SERVICE) ?: throw GattException("peer has no mesh service")
        hello = service.getCharacteristic(BleUuids.HELLO)
        bundle = service.getCharacteristic(BleUuids.BUNDLE)
        acks = service.getCharacteristic(BleUuids.ACKS)
        if (hello == null || bundle == null) throw GattException("peer is missing HELLO/BUNDLE")
    }

    override suspend fun readHello(): ByteArray = readValue(hello ?: throw GattException("no HELLO"))

    override suspend fun readAcks(): ByteArray = readValue(acks ?: throw GattException("no ACKS"))

    /**
     * Writes one bundle message: mesh-core [Wire.chunk] (no header if it fits one write, else 4-byte
     * framed chunks of `min(MTU - 3, 512)` bytes). The response to the last write says whether the peer
     * stored it (0) or refused it ([BleUuids.APP_ERROR_REFUSED]).
     */
    override suspend fun writeBundle(payload: ByteArray): WriteResult {
        val ch = bundle ?: throw GattException("no BUNDLE")
        val chunks = Wire.chunk(payload, mtu)
        chunks.forEachIndexed { i, chunk ->
            val r = op(timeouts.writeMs) { write(it, ch, chunk) }
            bytesWritten += chunk.size
            val last = i == chunks.size - 1
            when {
                r.status == BluetoothGatt.GATT_SUCCESS -> if (last) return WriteResult.STORED
                last && r.status == BleUuids.APP_ERROR_REFUSED -> return WriteResult.REFUSED
                else -> throw GattException("write chunk ${i + 1}/${chunks.size} failed (status ${r.status})")
            }
        }
        return WriteResult.STORED
    }

    /** One characteristic read. Values are at most 512 bytes; Android's stack issues Read Blob for the tail. */
    private suspend fun readValue(ch: BluetoothGattCharacteristic): ByteArray {
        val r = op(timeouts.readMs) { it.readCharacteristic(ch) }
        if (r.status != BluetoothGatt.GATT_SUCCESS) throw GattException("read ${ch.uuid.short()} failed (status ${r.status})")
        val value = r.value ?: throw GattException("read ${ch.uuid.short()} returned nothing")
        bytesRead += value.size
        return value
    }

    @Suppress("DEPRECATION")
    private fun write(g: BluetoothGatt, ch: BluetoothGattCharacteristic, value: ByteArray): Boolean =
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            g.writeCharacteristic(ch, value, BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT) == BluetoothStatusCodes.SUCCESS
        } else {
            ch.writeType = BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT
            ch.value = value
            g.writeCharacteristic(ch)
        }

    private suspend fun op(timeoutMs: Long, start: (BluetoothGatt) -> Boolean): OpResult = opMutex.withLock {
        val g = gatt ?: throw GattException("not connected")
        if (disconnected) throw GattException("disconnected")
        val d = CompletableDeferred<OpResult>()
        pending = d
        try {
            val started = try {
                start(g)
            } catch (e: SecurityException) {
                throw GattException("no BLUETOOTH_CONNECT permission")
            }
            if (!started) throw GattException("GATT busy or disconnected")
            withTimeoutOrNull(timeoutMs) { d.await() } ?: throw GattException("GATT operation timed out after $timeoutMs ms")
        } finally {
            pending = null
        }
    }

    override fun close() {
        val g = gatt ?: return
        gatt = null
        disconnected = true
        pending?.completeExceptionally(GattException("closed"))
        try {
            g.disconnect()
        } catch (e: Exception) {
            Log.w(TAG, "disconnect", e)
        }
        try {
            g.close()
        } catch (e: Exception) {
            Log.w(TAG, "close", e)
        }
    }

    private fun UUID.short() = toString().takeLast(4)

    private companion object {
        const val TAG = "GattClientSession"
    }
}
