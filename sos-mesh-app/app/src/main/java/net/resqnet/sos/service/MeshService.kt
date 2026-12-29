package net.resqnet.sos.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import net.resqnet.mesh.Advertisement
import net.resqnet.mesh.FieldEvent
import net.resqnet.mesh.Priority
import net.resqnet.mesh.WakeSchedule
import net.resqnet.sos.MainActivity
import net.resqnet.sos.MeshGraph
import net.resqnet.sos.R
import net.resqnet.sos.ble.BlePermissions
import net.resqnet.sos.ble.BleRadio
import net.resqnet.sos.ble.GattClientSession
import net.resqnet.sos.ble.GattServerHost
import net.resqnet.sos.ble.Neighbour
import net.resqnet.sos.ble.NeighbourTable
import net.resqnet.sos.ble.PeerCooldown
import net.resqnet.sos.fieldlog.FieldLogText
import net.resqnet.sos.gateway.BackoffPolicy
import net.resqnet.sos.gateway.GatewaySyncWorker
import net.resqnet.sos.gateway.UploadResult
import net.resqnet.sos.graph
import net.resqnet.sos.mesh.ContactContext
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.abs

/**
 * Foreground service that runs the mesh: BLE advertise/scan on the spec 4.7 wake schedule, the GATT
 * server (always open while Bluetooth is on), GATT client contacts one peer at a time, gateway uploads
 * while online, battery sampling and the persistent notification.
 * Foreground types: connectedDevice (always) + location (when location permission is granted; needed for
 * BLE scanning in the background on Android 8-11).
 */
class MeshService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private lateinit var graph: MeshGraph
    private lateinit var radio: BleRadio
    private lateinit var server: GattServerHost

    private val neighbours = NeighbourTable(NEIGHBOUR_TIMEOUT_MS)
    private val cooldown = PeerCooldown()
    private val devices = ConcurrentHashMap<String, BluetoothDevice>() // node tag -> latest device handle
    private val tagToNode = ConcurrentHashMap<String, String>() // node tag -> node id learned from HELLO
    private val addressToNode = ConcurrentHashMap<String, String>() // BLE address -> node id learned from HELLO
    private val decidedByContact = ConcurrentHashMap<String, MutableSet<String>>() // "tag@firstSeen" -> plan() decided set
    // Contacts whose 4.1 score update is done ("tag@firstSeen"), plus "tag@firstSeen|gw" once a gateway update was applied.
    private val scoredContacts: MutableSet<String> = ConcurrentHashMap.newKeySet()
    private val idleSessions: MutableSet<String> = ConcurrentHashMap.newKeySet() // contacts that had an ACK-only session
    private val contactLabels = ConcurrentHashMap<String, String>() // "tag@firstSeen" -> peer label logged at contact_start
    private val inbound = ConcurrentHashMap<String, Int>() // client address -> bundles received this connection
    private val forceUpload = AtomicBoolean(false)

    @Volatile private var awake = false
    @Volatile private var contactInProgress = false
    @Volatile private var contacts = 0
    @Volatile private var lastAdvert: Advertisement? = null
    @Volatile private var lastAdvertMs = 0L
    private var lastNotificationText: String? = null
    private var bluetoothReceiverRegistered = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        graph = applicationContext.graph
        createChannel()
        val foregroundError = startInForeground()
        if (foregroundError != null) {
            // Every startForeground variant failed. Stopping is all that is left; on some Android versions the
            // system still reports "did not then call startForeground" for this start, which nothing in the app
            // can avoid once startForeground itself throws. The UI shows the reason while the process lives.
            Log.e(TAG, "could not enter the foreground ($foregroundError); stopping")
            graph.updateStatus { it.copy(serviceRunning = false, serviceError = "could not start in the foreground: $foregroundError") }
            stopSelf()
            return
        }
        running = true
        radio = BleRadio(this, onAdvert = ::onAdvert, onError = ::onRadioError)
        server = GattServerHost(this, serverHandler)
        registerBluetoothReceiver()
        graph.connectivity.start()
        graph.node.battery = graph.batteryLevel()
        graph.updateStatus { it.copy(serviceRunning = true, radioError = null, serviceError = null) }
        if (radio.isEnabled()) server.open()

        scope.launch { wakeLoop() }
        scope.launch { contactLoop() }
        scope.launch { advertLoop() }
        scope.launch(Dispatchers.IO) { uploadLoop() }
        scope.launch { statusLoop() }
        scope.launch(Dispatchers.IO) { housekeepingLoop() }
        scope.launch { watchConnectivity() }
        scope.launch { watchCredentials() }
        scope.launch { graph.settings.flow.collect { graph.applySettings() } }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            graph.settings.update { it.copy(relayEnabled = false) }
            stopSelf()
            return START_NOT_STICKY
        }
        return START_STICKY
    }

    override fun onDestroy() {
        running = false
        scope.cancel()
        if (::radio.isInitialized) radio.stopAll()
        if (::server.isInitialized) server.close()
        if (bluetoothReceiverRegistered) {
            try {
                unregisterReceiver(bluetoothReceiver)
            } catch (_: Exception) {
            }
        }
        if (::graph.isInitialized) {
            endAllContacts("service_stopped")
            graph.node.persistGatewayScore()
            graph.updateStatus { it.copy(serviceRunning = false, awake = false, neighbours = 0) }
        }
        super.onDestroy()
    }

    // ---- foreground --------------------------------------------------------------------------------

    /**
     * Enters the foreground; returns null on success, else the last error. Must call startForeground before
     * onCreate returns whenever possible: a service started with startForegroundService that stops without
     * it crashes the app ("did not then call startForeground") on several Android versions.
     * Order: connectedDevice + location, connectedDevice alone (location is refused when started from the
     * background, e.g. after boot), then on Android 10+ the untyped call (manifest types; on Android 10 to 13
     * it does not check the per-type permissions). Before Android 10 the first attempt is already untyped.
     */
    private fun startInForeground(): String? {
        val notification = buildNotification("Starting mesh relay")
        val base = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE else 0
        val withLocation = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q && BlePermissions.hasLocation(this)) {
            base or ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
        } else {
            base
        }
        var error = "unknown"
        for (types in listOf(withLocation, base).distinct()) {
            try {
                ServiceCompat.startForeground(this, NOTIFICATION_ID, notification, types)
                return null
            } catch (e: Exception) {
                error = "${e.javaClass.simpleName}: ${e.message}"
                Log.w(TAG, "startForeground(types=$types) failed: $error")
            }
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            try {
                startForeground(NOTIFICATION_ID, notification)
                return null
            } catch (e: Exception) {
                error = "${e.javaClass.simpleName}: ${e.message}"
                Log.w(TAG, "untyped startForeground failed: $error")
            }
        }
        return error.take(120)
    }

    private fun createChannel() {
        val nm = getSystemService(NotificationManager::class.java) ?: return
        nm.createNotificationChannel(
            NotificationChannel(CHANNEL, getString(R.string.notification_channel), NotificationManager.IMPORTANCE_LOW).apply {
                description = "Shows that this phone relays SOS messages over Bluetooth"
                setShowBadge(false)
            },
        )
    }

    private fun buildNotification(text: String): Notification {
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val stop = PendingIntent.getService(
            this, 1, Intent(this, MeshService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return NotificationCompat.Builder(this, CHANNEL)
            .setContentTitle("ResQNet SOS mesh")
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setSmallIcon(R.drawable.ic_sos)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .setContentIntent(open)
            .addAction(0, "Stop relay", stop)
            .build()
    }

    private fun updateNotification() {
        val s = graph.status.value
        val text = buildString {
            append(s.roleLabel)
            append(" · ").append(s.neighbours).append(" nearby")
            append(" · ").append(s.carried).append(" carried")
            if (s.carriedP0 > 0) append(" (").append(s.carriedP0).append(" SOS)")
            if (!s.bluetoothOn) append(" · Bluetooth OFF")
            if (s.online && !s.credentialsSet) append(" · online, not registered")
        }
        if (text == lastNotificationText) return
        lastNotificationText = text
        try {
            getSystemService(NotificationManager::class.java)?.notify(NOTIFICATION_ID, buildNotification(text))
        } catch (e: SecurityException) {
            // POST_NOTIFICATIONS denied: the service keeps running without a visible notification.
        }
    }

    // ---- radio state -------------------------------------------------------------------------------

    private fun wake() {
        awake = true
        if (!radio.isEnabled() || !BlePermissions.hasRequired(this)) return
        if (!server.isOpen) server.open()
        advertiseNow(force = false)
        radio.startScan()
    }

    private fun sleep() {
        awake = false
        radio.stopScan()
        radio.stopAdvertising()
        lastAdvert = null
    }

    /** Spec 4.7 via mesh-core WakeSchedule.isAwake (wall-clock aligned periods, so neighbours' windows overlap). */
    private suspend fun wakeLoop() {
        while (scope.isActive) {
            val cfg = graph.settings.protocolConfig()
            val node = graph.node
            val shouldWake = WakeSchedule.isAwake(cfg, node.battery, node.carryingP0(), node.isGateway, System.currentTimeMillis() / 1000)
            if (shouldWake && (!awake || !radio.scanning)) {
                wake()
            } else if (!shouldWake && awake && !contactInProgress) {
                sleep()
            }
            delay(1000L - System.currentTimeMillis() % 1000L + 5) // tick just after each second boundary
        }
    }

    private fun advertiseNow(force: Boolean) {
        if (!awake || !radio.isEnabled()) return
        val adv = graph.node.advert()
        val prev = lastAdvert
        val now = System.currentTimeMillis()
        val changed = prev == null || !radio.advertising ||
            prev.isGateway != adv.isGateway || prev.lowBattery != adv.lowBattery || prev.carryingP0 != adv.carryingP0 ||
            prev.bundleCount != adv.bundleCount || abs(prev.batteryPct - adv.batteryPct) >= 2 || abs(prev.gwScore - adv.gwScore) >= 0.05
        if (!changed && !force) return
        if (!force && prev != null && now - lastAdvertMs < 2_000) return // avoid restart storms
        radio.advertise(adv.encode())
        lastAdvert = adv
        lastAdvertMs = now
    }

    private suspend fun advertLoop() {
        while (scope.isActive) {
            withTimeoutOrNull(5_000) { graph.node.changes.first() }
            advertiseNow(force = false)
        }
    }

    private fun onRadioError(message: String) {
        Log.w(TAG, message)
        graph.updateStatus { it.copy(radioError = message) }
    }

    private val bluetoothReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            when (intent.getIntExtra(BluetoothAdapter.EXTRA_STATE, BluetoothAdapter.ERROR)) {
                BluetoothAdapter.STATE_TURNING_OFF -> {
                    radio.stopAll()
                    server.close()
                }
                BluetoothAdapter.STATE_OFF -> {
                    radio.onBluetoothOff()
                    server.onBluetoothOff()
                    endAllContacts("bluetooth_off")
                    graph.updateStatus { it.copy(bluetoothOn = false) }
                }
                BluetoothAdapter.STATE_ON -> {
                    graph.updateStatus { it.copy(bluetoothOn = true, radioError = null) }
                    server.open()
                    if (awake) wake()
                }
            }
        }
    }

    private fun registerBluetoothReceiver() {
        ContextCompat.registerReceiver(
            this, bluetoothReceiver, IntentFilter(BluetoothAdapter.ACTION_STATE_CHANGED), ContextCompat.RECEIVER_NOT_EXPORTED,
        )
        bluetoothReceiverRegistered = true
    }

    // ---- scanning and contacts ---------------------------------------------------------------------

    private fun peerLabel(tag: String): String = tagToNode[tag] ?: "tag:$tag"

    /**
     * Field-log label of a GATT client that connected to our server. Android usually connects from a different
     * random address than the one it advertises with, so this is often `addr:<mac>`; it is the node id when a
     * HELLO read from that address (as client) or the scanner's tag for it identified the peer.
     */
    private fun labelForAddress(address: String): String =
        addressToNode[address] ?: neighbours.byAddress(address)?.let { peerLabel(it.tag) } ?: "addr:$address"

    private fun rememberPeer(tag: String, address: String?, nodeId: String) {
        tagToNode[tag] = nodeId
        if (address != null) {
            if (addressToNode.size > MAX_ADDRESSES) addressToNode.clear() // addresses rotate; keep the map small
            addressToNode[address] = nodeId
        }
    }

    /**
     * Spec 4.1 update from the peer's advertisement (spec 5: gateway flag and gw_score), so a phone also learns
     * from peers it never reads a HELLO from: an idle phone (nothing to send) or the GATT server side, which never
     * sees the client's HELLO. At most once per radio contact, shared with the GATT path through [scoredContacts];
     * the one exception is a peer that turns into a gateway during the contact, which counts once more as a
     * meeting with a gateway. A peer advertising neither the flag nor a score is left to the HELLO of a GATT
     * session (transitivity with g_B = 0 changes nothing anyway). The advertised score is quantised to 1/255.
     */
    private fun scoreFromAdvert(key: String, adv: Advertisement): Boolean {
        val apply = when {
            adv.isGateway -> scoredContacts.add(key + GW_MARK).also { if (it) scoredContacts.add(key) }
            adv.gwScore > 0.0 -> scoredContacts.add(key)
            else -> false
        }
        if (apply) graph.node.onPeerAdvert(adv.isGateway, adv.gwScore)
        return apply
    }

    private fun onAdvert(device: BluetoothDevice, rssi: Int, adv: Advertisement) {
        val tag = adv.nodeTagHex
        if (tag == graph.node.nodeTag) return
        val now = System.currentTimeMillis()
        val seen = neighbours.onSeen(tag, device.address, rssi, adv, now)
        devices[tag] = device
        tagToNode[tag]?.let { id -> addressToNode.putIfAbsent(device.address, id) }
        val scored = (seen.contactStarted || seen.advertChanged) && scoreFromAdvert(contactKey(seen.neighbour), adv)
        if (seen.contactStarted) {
            // contact_end must name the peer the same way, or the analyser cannot pair start and end.
            val label = peerLabel(tag).also { contactLabels[contactKey(seen.neighbour)] = it }
            graph.fieldLog.log(
                FieldEvent.CONTACT_START, peer = label, rssi = rssi,
                detail = FieldLogText.detail(
                    "tag" to tag, "gateway" to adv.isGateway, "low_battery" to adv.lowBattery,
                    "peer_battery_pct" to adv.batteryPct, "peer_bundles" to adv.bundleCount,
                    "peer_gw_score" to String.format(Locale.ROOT, "%.3f", adv.gwScore), "score_updated" to scored,
                ),
            )
        }
        // A peer that just became a gateway, or now carries different bundles, is worth contacting again soon.
        if (seen.advertChanged && (adv.isGateway || adv.carryingP0)) cooldown.reset(tag)
        val n = seen.neighbour
        scope.launch(Dispatchers.IO) { graph.peers.onSeen(n) }
    }

    private fun expireNeighbours(now: Long) {
        for (n in neighbours.expire(now)) endContact(n, now, "timeout")
    }

    private fun endContact(n: Neighbour, now: Long, reason: String) {
        devices.remove(n.tag)
        val key = contactKey(n)
        decidedByContact.remove(key)
        scoredContacts.remove(key)
        scoredContacts.remove(key + GW_MARK)
        idleSessions.remove(key)
        val label = contactLabels.remove(key) ?: peerLabel(n.tag)
        graph.fieldLog.log(
            FieldEvent.CONTACT_END, peer = label, rssi = n.rssi,
            detail = FieldLogText.detail(
                "contact_s" to (n.lastSeenMs - n.firstSeenMs) / 1000, "tag" to n.tag, "reason" to reason,
                // contact_start may have used tag:<tag> before the first HELLO; name the node for the analyser.
                "node" to tagToNode[n.tag]?.takeIf { it != label },
            ),
        )
    }

    private fun endAllContacts(reason: String) {
        val now = System.currentTimeMillis()
        for (n in neighbours.clear()) endContact(n, now, reason)
    }

    private fun contactKey(n: Neighbour) = "${n.tag}@${n.firstSeenMs}"

    private suspend fun contactLoop() {
        while (scope.isActive) {
            delay(CONTACT_TICK_MS)
            if (!awake || !radio.isEnabled() || !BlePermissions.hasRequired(this)) continue
            val store = graph.store
            val node = graph.node
            val cfg = graph.settings.protocolConfig()
            val selfLow = node.lowBattery(cfg)
            // Holding nothing, the only reason to connect is the peer's ACKs (4.2 step 2): one ACK-only session per
            // radio contact, to a gateway or to a peer that advertises bundles (it may hold acks we lack). Not when
            // ACKs are off or this phone is LOW_BATTERY. The gateway score needs no connection (scoreFromAdvert).
            val idle = store.count() == 0
            if (idle && (!cfg.acks || selfLow)) continue
            // LOW_BATTERY sends only its own bundles to relays (4.3), but hands everything to a gateway (10.1).
            val gatewaysOnly = selfLow && store.carriedOwnCount() == 0
            val now = System.currentTimeMillis()
            val candidate = neighbours.active(now)
                .filter { devices.containsKey(it.tag) && cooldown.canConnect(it.tag, now) }
                .filter {
                    if (idle) {
                        contactKey(it) !in idleSessions &&
                            (it.advert.isGateway || (it.advert.bundleCount > 0 && !it.advert.lowBattery))
                    } else {
                        it.advert.isGateway || (!gatewaysOnly && !it.advert.lowBattery) // a LOW_BATTERY peer gets nothing (4.3)
                    }
                }
                .sortedWith(
                    compareByDescending<Neighbour> { it.advert.isGateway }
                        .thenByDescending { it.advert.gwScore }
                        .thenByDescending { it.rssi },
                )
                .firstOrNull() ?: continue
            if (!cooldown.tryBegin(candidate.tag, now)) continue
            if (idle) idleSessions += contactKey(candidate)
            runContact(candidate)
        }
    }

    private suspend fun runContact(n: Neighbour) {
        val device = devices[n.tag] ?: run {
            cooldown.end(n.tag, success = false, nowMs = System.currentTimeMillis())
            return
        }
        val session = GattClientSession(this, device)
        var ok = false
        var scoreKey: String? = null // claimed in scoredContacts by this session
        var scoreDone = false
        contactInProgress = true
        try {
            val outcome = withTimeoutOrNull(CONTACT_TIMEOUT_MS) {
                withContext(Dispatchers.IO) {
                    session.open()
                    val now = System.currentTimeMillis()
                    val key = contactKey(neighbours.get(n.tag) ?: n)
                    // 4.1: once per radio contact, not per GATT session; the advertisement may already have done it.
                    val claim = scoredContacts.add(key)
                    if (claim) scoreKey = key
                    val ctx = ContactContext(
                        peerTag = n.tag,
                        rssi = neighbours.get(n.tag)?.rssi ?: n.rssi,
                        neighbourCount = neighbours.activeCount(now),
                        contactSeconds = neighbours.contactSeconds(n.tag, now),
                        deadlineMs = now + CONTACT_BUDGET_MS,
                        mtu = session.mtu,
                        updateScore = claim,
                    )
                    val decided = decidedByContact.getOrPut(key) { ConcurrentHashMap.newKeySet() }
                    graph.node.runClientContact(session, ctx, decided).also {
                        if (it.scoreUpdated) {
                            scoreDone = true
                            if (it.peerIsGateway) scoredContacts += key + GW_MARK
                        }
                    }
                }
            }
            if (outcome == null) {
                logSessionFailure(n, "session timeout")
            } else {
                outcome.peerNodeId?.let { rememberPeer(n.tag, device.address, it) }
                ok = outcome.success
                contacts++
                graph.updateStatus {
                    it.copy(
                        contacts = contacts,
                        lastContact = "${peerLabel(n.tag).take(13)}: sent ${outcome.sent}/${outcome.planned}" +
                            (outcome.error?.let { e -> " ($e)" } ?: ""),
                    )
                }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            logSessionFailure(n, e.message ?: e.javaClass.simpleName)
        } finally {
            scoreKey?.let { if (!scoreDone) scoredContacts.remove(it) } // failed before HELLO: a later session may score
            session.close()
            cooldown.end(n.tag, ok, System.currentTimeMillis())
            contactInProgress = false
        }
    }

    /**
     * A GATT session that failed before HELLO was read. The section 9 event list has no session-failure
     * event, so it is logged as `hello` with an empty bytes column and `error=...` in detail.
     */
    private fun logSessionFailure(n: Neighbour, message: String) {
        Log.i(TAG, "contact with ${n.tag} failed: $message")
        graph.fieldLog.log(
            FieldEvent.HELLO, peer = peerLabel(n.tag), rssi = n.rssi,
            detail = FieldLogText.detail("error" to message.take(80), "tag" to n.tag, "failures" to cooldown.failures(n.tag) + 1),
        )
        scope.launch(Dispatchers.IO) {
            graph.peers.onContact(n.tag, tagToNode[n.tag], 0, 0, "error: ${message.take(60)}", System.currentTimeMillis())
        }
        graph.updateStatus { it.copy(lastContact = "${peerLabel(n.tag).take(13)}: failed ($message)") }
    }

    private val serverHandler = object : GattServerHost.Handler {
        override fun helloPayload(): ByteArray = graph.node.helloPayload()

        override fun acksPayload(): ByteArray = graph.node.acksPayload()

        override fun onBundle(payload: ByteArray, device: BluetoothDevice): Boolean {
            val n = neighbours.byAddress(device.address)
            val label = labelForAddress(device.address)
            val stored = graph.node.onBundleReceived(payload, label, n?.rssi)
            if (stored) inbound.merge(device.address, 1) { a, b -> a + b }
            return stored
        }

        override fun onClientConnected(device: BluetoothDevice) {
            inbound[device.address] = 0
        }

        override fun onClientDisconnected(device: BluetoothDevice) {
            val count = inbound.remove(device.address) ?: 0
            if (count > 0) {
                val tag = neighbours.byAddress(device.address)?.tag ?: "addr:${device.address}"
                val nodeId = tagToNode[tag] ?: addressToNode[device.address]
                scope.launch(Dispatchers.IO) {
                    graph.peers.onContact(tag, nodeId, 0, count, "inbound $count", System.currentTimeMillis())
                }
            }
        }

        override fun onError(message: String) = onRadioError(message)
    }

    // ---- gateway ------------------------------------------------------------------------------------

    private suspend fun watchConnectivity() {
        graph.connectivity.online.collect { online ->
            val was = graph.node.online
            graph.node.online = online
            if (online && !was) {
                forceUpload.set(true)
                graph.node.requestUpload()
                GatewaySyncWorker.kickNow(this)
            }
            graph.node.notifyChanged() // gateway flag in the advertisement
        }
    }

    private suspend fun watchCredentials() {
        graph.credentials.configured.collect { set ->
            graph.node.credentialsSet = set
            if (set) {
                graph.uploader.resetRejections()
                forceUpload.set(true)
                graph.node.requestUpload()
            }
            graph.node.notifyChanged()
        }
    }

    /** Uploads while this phone is a gateway; exponential backoff on failures (WorkManager covers the rest). */
    private suspend fun uploadLoop() {
        val backoff = BackoffPolicy(baseMs = 10_000, maxMs = 10 * 60_000, jitter = 0.2)
        var attempt = 0
        while (scope.isActive) {
            var waitMs = UPLOAD_IDLE_MS
            if (graph.node.isGateway && graph.store.count() > 0) {
                val r = graph.uploader.uploadOnce()
                graph.onUploadResult(r)
                when {
                    r.retryable -> {
                        attempt++
                        waitMs = backoff.delayMs(attempt)
                    }
                    r is UploadResult.HttpError -> waitMs = 5 * 60_000L // credentials / clock problem: do not hammer
                    else -> attempt = 0
                }
            }
            val deadline = System.currentTimeMillis() + waitMs
            while (scope.isActive) {
                val left = deadline - System.currentTimeMillis()
                if (left <= 0) break
                withTimeoutOrNull(left) { graph.node.uploadRequests.receive() } ?: break
                if (forceUpload.getAndSet(false)) {
                    attempt = 0
                    break
                }
                if (attempt == 0) break // not backing off: upload right away
            }
        }
    }

    // ---- status and housekeeping --------------------------------------------------------------------

    private suspend fun statusLoop() {
        while (scope.isActive) {
            val now = System.currentTimeMillis()
            expireNeighbours(now)
            val node = graph.node
            val store = graph.store
            val cfg = graph.settings.protocolConfig()
            graph.updateStatus {
                it.copy(
                    serviceRunning = running, // false once onDestroy started, so a late tick cannot undo it
                    bluetoothOn = radio.isEnabled(),
                    permissionsOk = BlePermissions.hasRequired(this),
                    advertisingOk = radio.advertising || !awake,
                    online = node.online,
                    credentialsSet = node.credentialsSet,
                    isGateway = node.isGateway,
                    neighbours = neighbours.activeCount(now),
                    carried = store.count(),
                    carriedP0 = store.carriedCount(Priority.P0),
                    battery = node.battery,
                    lowBattery = node.lowBattery(cfg),
                    gwScore = node.gatewayScore(now / 1000),
                    awake = awake,
                    protocol = cfg.protocol,
                    contacts = contacts,
                )
            }
            updateNotification()
            delay(STATUS_TICK_MS)
        }
    }

    private suspend fun housekeepingLoop() {
        var tick = 0L
        while (scope.isActive) {
            try {
                graph.node.battery = graph.batteryLevel()
                if (tick % 2 == 0L) { // every 60 s
                    graph.node.purgeExpired()
                    graph.node.persistGatewayScore()
                    graph.fieldLog.log(
                        FieldEvent.BATTERY,
                        detail = FieldLogText.detail(
                            // analyze_field_logs.py groups rows by session=; the default label is left out so
                            // separate trials that kept it are still split by time gaps.
                            "session" to graph.fieldLog.session.takeIf { it != "trial" },
                            "awake" to awake, "neighbours" to neighbours.activeCount(System.currentTimeMillis()),
                            "carried" to graph.store.count(), "gateway" to graph.node.isGateway,
                        ),
                    )
                }
                if (tick % 20 == 0L) graph.store.trimDeliveredCache() // every 10 min
                if (!graph.connectivity.online.value) graph.connectivity.refresh()
            } catch (e: Exception) {
                Log.w(TAG, "housekeeping", e)
            }
            tick++
            delay(30_000)
        }
    }

    companion object {
        private const val TAG = "MeshService"
        const val ACTION_STOP = "net.resqnet.sos.action.STOP_RELAY"
        const val NOTIFICATION_ID = 42
        const val CHANNEL = "mesh_relay"
        private const val NEIGHBOUR_TIMEOUT_MS = 30_000L
        private const val CONTACT_TICK_MS = 1_000L
        private const val CONTACT_TIMEOUT_MS = 45_000L
        private const val CONTACT_BUDGET_MS = 30_000L
        private const val STATUS_TICK_MS = 2_000L
        private const val UPLOAD_IDLE_MS = 30_000L
        private const val GW_MARK = "|gw"
        private const val MAX_ADDRESSES = 1_000

        /** True while an instance is running in this process (for the UI and tests). */
        @Volatile var running: Boolean = false

        /**
         * Starts the relay if the required permissions are granted. Returns false otherwise, or if Android
         * refuses a foreground start from the background.
         */
        fun start(ctx: Context): Boolean {
            if (!BlePermissions.hasRequired(ctx)) return false
            return try {
                ContextCompat.startForegroundService(ctx, Intent(ctx, MeshService::class.java))
                true
            } catch (e: Exception) {
                Log.w(TAG, "startForegroundService refused: ${e.javaClass.simpleName}")
                false
            }
        }

        fun stop(ctx: Context) {
            ctx.stopService(Intent(ctx, MeshService::class.java))
        }
    }
}
