package net.resqnet.sos

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.bluetooth.BluetoothManager
import android.bluetooth.le.AdvertiseCallback
import android.bluetooth.le.AdvertiseData
import android.bluetooth.le.AdvertiseSettings
import android.bluetooth.le.ScanCallback
import android.bluetooth.le.ScanFilter
import android.bluetooth.le.ScanResult
import android.bluetooth.le.ScanSettings
import android.content.Intent
import android.os.ParcelUuid
import androidx.core.app.NotificationCompat
import androidx.lifecycle.LifecycleService
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import net.resqnet.mesh.Bundle
import net.resqnet.mesh.GossipEngine
import net.resqnet.mesh.LinkContext
import net.resqnet.mesh.OfferHash
import net.resqnet.mesh.Priority
import net.resqnet.mesh.awakeSeconds
import java.util.UUID

/**
 * Foreground service: advertises a compact P0 beacon, scans for peers, and relays bundles.
 *
 * Over the air (BLE extended advertising, service data under RESQNET_UUID):
 *   [1 byte flags: bit0 gateway, bit1 carrying P0][1 byte battery 0-100][4 bytes OfferHash seed]
 * Bundle transfer happens over a GATT connection opened by the scanner (BleGattRelay, omitted
 * here for brevity: read peer OfferHash -> write missing bundles in priority order).
 *
 * NOT compiled in the CI environment that produced this file (no Android SDK there). The protocol
 * logic it calls (GossipEngine, OfferHash, AckManager, GatewaySync) lives in :mesh-core and is unit
 * tested. Field-test on 4+ devices from 2+ OEMs before relying on it (BLE stacks differ widely).
 */
class MeshService : LifecycleService() {
    private lateinit var store: RoomBundleStore
    private val gossip = GossipEngine()

    override fun onCreate() {
        super.onCreate()
        store = RoomBundleStore(MeshDatabase.get(this).bundles())
        startForeground(NOTIFICATION_ID, notification("Relaying emergency messages nearby"))
        startRadio()
        lifecycleScope.launch { dutyCycleLoop() }
        GatewaySyncWorker.schedule(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        intent?.getStringExtra(EXTRA_SOS_TYPE)?.let { type ->
            val b = Bundle(
                msgId = UUID.randomUUID().toString(),
                priority = Priority.P0,
                originTs = java.time.Instant.now().toString(),
                lat = intent.getDoubleExtra(EXTRA_LAT, 0.0),
                lng = intent.getDoubleExtra(EXTRA_LNG, 0.0),
                type = type,
                originDeviceId = DeviceIdentity.id(this),
                text = intent.getStringExtra(EXTRA_TEXT),
            )
            store.put(b)
            restartAdvertising() // P0 flag on: neighbours wake up for us
        }
        return START_STICKY
    }

    private suspend fun dutyCycleLoop() {
        while (true) {
            val carryingP0 = store.all().any { it.priority == Priority.P0 }
            val on = awakeSeconds(BatteryInfo.level(this), carryingP0, isGateway = Connectivity.online(this))
            startRadio()
            delay(on * 1000L)
            if (on < 10) {
                stopRadio()
                delay((10 - on) * 1000L)
            }
        }
    }

    @SuppressLint("MissingPermission") // requested in MainActivity before the service starts
    private fun startRadio() {
        val adapter = getSystemService(BluetoothManager::class.java)?.adapter ?: return
        val advertiser = adapter.bluetoothLeAdvertiser ?: return
        val scanner = adapter.bluetoothLeScanner ?: return
        advertiser.startAdvertising(
            AdvertiseSettings.Builder().setAdvertiseMode(AdvertiseSettings.ADVERTISE_MODE_BALANCED).setConnectable(true).build(),
            AdvertiseData.Builder().addServiceData(ParcelUuid(RESQNET_UUID), beacon()).build(),
            advertiseCallback,
        )
        scanner.startScan(
            listOf(ScanFilter.Builder().setServiceUuid(ParcelUuid(RESQNET_UUID)).build()),
            ScanSettings.Builder().setScanMode(ScanSettings.SCAN_MODE_LOW_POWER).build(),
            scanCallback,
        )
    }

    @SuppressLint("MissingPermission")
    private fun stopRadio() {
        val adapter = getSystemService(BluetoothManager::class.java)?.adapter ?: return
        adapter.bluetoothLeAdvertiser?.stopAdvertising(advertiseCallback)
        adapter.bluetoothLeScanner?.stopScan(scanCallback)
    }

    private fun restartAdvertising() {
        stopRadio()
        startRadio()
    }

    private fun beacon(): ByteArray {
        val carryingP0 = store.all().any { it.priority == Priority.P0 }
        val flags = (if (Connectivity.online(this)) 1 else 0) or (if (carryingP0) 2 else 0)
        return byteArrayOf(flags.toByte(), (BatteryInfo.level(this) * 100).toInt().toByte())
    }

    private val advertiseCallback = object : AdvertiseCallback() {}

    private val scanCallback = object : ScanCallback() {
        override fun onScanResult(callbackType: Int, result: ScanResult) {
            val data = result.scanRecord?.getServiceData(ParcelUuid(RESQNET_UUID)) ?: return
            val link = LinkContext(
                neighbourCount = NeighbourTable.seen(result.device.address),
                peerBattery = (data.getOrNull(1)?.toInt() ?: 50) / 100.0,
                peerIsGateway = (data.getOrNull(0)?.toInt() ?: 0) and 1 == 1,
                contactSeconds = NeighbourTable.contactSeconds(result.device.address),
            )
            lifecycleScope.launch {
                BleGattRelay.exchange(this@MeshService, result.device, store) { peerOffer: OfferHash ->
                    gossip.select(store, peerOffer, link)
                }
            }
        }
    }

    private fun notification(text: String): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Mesh relay", NotificationManager.IMPORTANCE_LOW))
        return NotificationCompat.Builder(this, CHANNEL)
            .setContentTitle("ResQNet SOS mesh")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
            .setOngoing(true)
            .build()
    }

    companion object {
        val RESQNET_UUID: UUID = UUID.fromString("7e5c0a1e-5e50-4d2b-9a3e-6d6573680001")
        const val NOTIFICATION_ID = 42
        const val CHANNEL = "mesh"
        const val EXTRA_SOS_TYPE = "sos_type"
        const val EXTRA_LAT = "lat"
        const val EXTRA_LNG = "lng"
        const val EXTRA_TEXT = "text"
    }
}
