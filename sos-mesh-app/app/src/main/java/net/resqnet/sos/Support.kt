package net.resqnet.sos

import android.annotation.SuppressLint
import android.bluetooth.BluetoothDevice
import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import net.resqnet.mesh.AckManager
import net.resqnet.mesh.Bundle
import net.resqnet.mesh.BundleStore
import net.resqnet.mesh.GatewaySync
import net.resqnet.mesh.OfferHash
import java.util.UUID
import java.util.concurrent.TimeUnit

object BatteryInfo {
    fun level(ctx: Context): Double =
        ctx.getSystemService(BatteryManager::class.java).getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY) / 100.0
}

object Connectivity {
    fun online(ctx: Context): Boolean {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val caps = cm.getNetworkCapabilities(cm.activeNetwork) ?: return false
        return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
    }
}

object DeviceIdentity {
    private fun prefs(ctx: Context) = EncryptedSharedPreferences.create(
        ctx, "resqnet_device",
        MasterKey.Builder(ctx).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build(),
        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
    )

    fun id(ctx: Context): String = prefs(ctx).getString("device_id", null) ?: UUID.randomUUID().toString().also {
        prefs(ctx).edit().putString("device_id", it).apply()
    }

    /** Issued once by a dispatcher (POST /api/mesh/devices) and entered/scanned on the gateway phone. */
    fun gatewaySecret(ctx: Context): String? = prefs(ctx).getString("gateway_secret", null)
    fun setGatewaySecret(ctx: Context, secret: String) = prefs(ctx).edit().putString("gateway_secret", secret).apply()
}

/** Rough neighbour bookkeeping for density (AdaptiveFlooding) and contact duration (BurstHandoff). */
object NeighbourTable {
    private val firstSeen = HashMap<String, Long>()
    private val lastSeen = HashMap<String, Long>()

    @Synchronized fun seen(address: String): Int {
        val now = System.currentTimeMillis()
        if (now - (lastSeen[address] ?: 0) > 30_000) firstSeen[address] = now
        lastSeen[address] = now
        lastSeen.entries.removeIf { now - it.value > 30_000 }
        return lastSeen.size
    }

    @Synchronized fun contactSeconds(address: String): Int =
        ((System.currentTimeMillis() - (firstSeen[address] ?: System.currentTimeMillis())) / 1000).toInt()
}

/** GATT exchange: read peer OfferHash, send what it lacks. Wire format details live in docs/SOS_MESH.md. */
object BleGattRelay {
    @SuppressLint("MissingPermission")
    suspend fun exchange(ctx: Context, device: BluetoothDevice, store: BundleStore, select: (OfferHash) -> List<Bundle>) {
        // Implementation outline (to complete during the device sprint):
        // 1. device.connectGatt(ctx, false, callback, TRANSPORT_LE); request MTU 247
        // 2. read characteristic OFFER -> (bits, hashes, bytes) -> OfferHash.fromBytes
        // 3. for each bundle in select(offer): write characteristic BUNDLE with GatewaySync.toJson(listOf(b))
        // 4. peer replies on characteristic ACK; AckManager(store).onRelayed(id)
    }
}

/** Uploads pending bundles whenever this phone has validated internet (it is then a gateway). */
class GatewaySyncWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val secret = DeviceIdentity.gatewaySecret(applicationContext) ?: return Result.success()
        val store = RoomBundleStore(MeshDatabase.get(applicationContext).bundles())
        val pending = store.all()
        if (pending.isEmpty()) return Result.success()
        val res = GatewaySync(BuildConfig.RESQNET_API, DeviceIdentity.id(applicationContext), secret).sync(pending.take(500))
        if (res.httpStatus != 200) return Result.retry()
        AckManager(store).onServerAcks(res.acks)
        return Result.success()
    }

    companion object {
        fun schedule(ctx: Context) {
            val req = PeriodicWorkRequestBuilder<GatewaySyncWorker>(15, TimeUnit.MINUTES)
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                .build()
            WorkManager.getInstance(ctx).enqueueUniquePeriodicWork("gateway-sync", ExistingPeriodicWorkPolicy.KEEP, req)
        }
    }
}
