package net.resqnet.sos.ble

import android.annotation.SuppressLint
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.le.AdvertiseCallback
import android.bluetooth.le.AdvertiseData
import android.bluetooth.le.AdvertiseSettings
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanFilter
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Context
import android.os.ParcelUuid
import android.util.Log
import net.resqnet.mesh.Advertisement
import net.resqnet.mesh.Wire

/**
 * Advertiser + scanner for the mesh service (spec section 5).
 *
 * Advertisement: connectable, legacy PDU, only the 8-byte service data under the 128-bit service
 * UUID (3 flags + 2 + 16 + 8 = 29 of 31 bytes), no name or TX power so it fits.
 * Scan: hardware filter on that service data with version byte 2, so scanning keeps working with
 * the screen off; Android allows at most 5 scan starts per 30 s, which [startScan] enforces.
 */
@SuppressLint("MissingPermission") // callers check BlePermissions.hasRequired first; SecurityException is caught
class BleRadio(
    private val ctx: Context,
    private val onAdvert: (device: BluetoothDevice, rssi: Int, advert: Advertisement) -> Unit,
    private val onError: (String) -> Unit,
) {
    private val manager: BluetoothManager? = ctx.getSystemService(BluetoothManager::class.java)
    val adapter: BluetoothAdapter? get() = manager?.adapter

    @Volatile var advertising = false
        private set
    @Volatile var scanning = false
        private set
    private var currentAdvert: ByteArray? = null
    private val scanStarts = ArrayDeque<Long>()

    fun isEnabled(): Boolean = try {
        adapter?.isEnabled == true
    } catch (e: SecurityException) {
        false
    }

    // ---- advertising ------------------------------------------------------------------------------

    private val advertiseCallback = object : AdvertiseCallback() {
        override fun onStartSuccess(settingsInEffect: AdvertiseSettings?) {
            advertising = true
        }

        override fun onStartFailure(errorCode: Int) {
            if (errorCode == AdvertiseCallback.ADVERTISE_FAILED_ALREADY_STARTED) {
                advertising = true
                return
            }
            advertising = false
            currentAdvert = null
            onError("advertising failed (code $errorCode)")
        }
    }

    /** Starts or refreshes the advertisement; no-op if the same payload is already on air. */
    @Synchronized
    fun advertise(payload: ByteArray) {
        if (advertising && currentAdvert?.contentEquals(payload) == true) return
        val advertiser = try {
            adapter?.bluetoothLeAdvertiser
        } catch (e: SecurityException) {
            null
        } ?: run {
            onError("BLE advertising not available")
            return
        }
        stopAdvertisingLocked()
        val settings = AdvertiseSettings.Builder()
            .setAdvertiseMode(AdvertiseSettings.ADVERTISE_MODE_LOW_LATENCY)
            .setTxPowerLevel(AdvertiseSettings.ADVERTISE_TX_POWER_HIGH)
            .setConnectable(true)
            .setTimeout(0)
            .build()
        val data = AdvertiseData.Builder()
            .setIncludeDeviceName(false)
            .setIncludeTxPowerLevel(false)
            .addServiceData(ParcelUuid(BleUuids.SERVICE), payload)
            .build()
        try {
            advertiser.startAdvertising(settings, data, advertiseCallback)
            currentAdvert = payload.copyOf()
            advertising = true // confirmed or reverted by the callback
        } catch (e: Exception) {
            advertising = false
            onError("startAdvertising: ${e.javaClass.simpleName}")
        }
    }

    @Synchronized
    fun stopAdvertising() = stopAdvertisingLocked()

    private fun stopAdvertisingLocked() {
        if (!advertising && currentAdvert == null) return
        try {
            adapter?.bluetoothLeAdvertiser?.stopAdvertising(advertiseCallback)
        } catch (e: Exception) {
            Log.w(TAG, "stopAdvertising", e)
        }
        advertising = false
        currentAdvert = null
    }

    // ---- scanning ---------------------------------------------------------------------------------

    private val scanCallback = object : ScanCallback() {
        override fun onScanResult(callbackType: Int, result: ScanResult) {
            handle(result)
        }

        override fun onBatchScanResults(results: MutableList<ScanResult>) {
            results.forEach { handle(it) }
        }

        override fun onScanFailed(errorCode: Int) {
            scanning = false
            onError("scan failed (code $errorCode)")
        }
    }

    private fun handle(result: ScanResult) {
        val data = result.scanRecord?.getServiceData(ParcelUuid(BleUuids.SERVICE)) ?: return
        val advert = Advertisement.decode(data) ?: return
        onAdvert(result.device, result.rssi, advert)
    }

    /** Returns false if scanning could not start (Bluetooth off, no permission, or start-rate limit). */
    @Synchronized
    fun startScan(nowMs: Long = System.currentTimeMillis()): Boolean {
        if (scanning) return true
        while (scanStarts.isNotEmpty() && nowMs - scanStarts.first() > SCAN_WINDOW_MS) scanStarts.removeFirst()
        if (scanStarts.size >= MAX_SCAN_STARTS) return false
        val scanner = try {
            adapter?.bluetoothLeScanner
        } catch (e: SecurityException) {
            null
        } ?: return false
        val filter = ScanFilter.Builder()
            .setServiceData(
                ParcelUuid(BleUuids.SERVICE),
                byteArrayOf(Wire.VERSION.toByte()),
                byteArrayOf(0xFF.toByte()),
            )
            .build()
        val settings = ScanSettings.Builder()
            .setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
            .setCallbackType(ScanSettings.CALLBACK_TYPE_ALL_MATCHES)
            .setReportDelay(0)
            .build()
        return try {
            scanner.startScan(listOf(filter), settings, scanCallback)
            scanStarts.addLast(nowMs)
            scanning = true
            true
        } catch (e: Exception) {
            onError("startScan: ${e.javaClass.simpleName}")
            false
        }
    }

    @Synchronized
    fun stopScan() {
        if (!scanning) return
        try {
            adapter?.bluetoothLeScanner?.stopScan(scanCallback)
        } catch (e: Exception) {
            Log.w(TAG, "stopScan", e)
        }
        scanning = false
    }

    fun stopAll() {
        stopScan()
        stopAdvertising()
    }

    /** After Bluetooth was switched off the stack forgets our advertiser and scanner. */
    @Synchronized
    fun onBluetoothOff() {
        advertising = false
        scanning = false
        currentAdvert = null
    }

    private companion object {
        const val TAG = "BleRadio"
        const val MAX_SCAN_STARTS = 4 // Android blocks the 6th start in 30 s; keep a margin
        const val SCAN_WINDOW_MS = 30_000L
    }
}
