package net.resqnet.sos

import android.app.Application
import android.content.Context
import android.os.BatteryManager
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import net.resqnet.sos.data.MeshDatabase
import net.resqnet.sos.data.NodeStateRepository
import net.resqnet.sos.data.PeerRepository
import net.resqnet.sos.data.RoomBundleStore
import net.resqnet.sos.fieldlog.FieldLogger
import net.resqnet.sos.gateway.ConnectivityMonitor
import net.resqnet.sos.gateway.GatewaySyncWorker
import net.resqnet.sos.gateway.GatewayUploader
import net.resqnet.sos.gateway.UploadResult
import net.resqnet.sos.mesh.MeshNode
import net.resqnet.sos.mesh.MeshStatus
import net.resqnet.sos.settings.AppSettings
import net.resqnet.sos.settings.CredentialStore
import net.resqnet.sos.sos.SosSender
import java.io.File

class App : Application() {
    val graph: MeshGraph by lazy { MeshGraph(this) }

    override fun onCreate() {
        super.onCreate()
        GatewaySyncWorker.schedulePeriodic(this)
    }
}

/** Process-wide objects shared by the service, the UI and WorkManager (a small manual DI graph). */
class MeshGraph(val context: Context) {
    val db: MeshDatabase = MeshDatabase.get(context)
    val settings = AppSettings(context)
    val credentials = CredentialStore(context)
    val nodeState = NodeStateRepository(db.nodeStateDao())
    val nodeId: String = nodeState.nodeId()
    val peers = PeerRepository(db.peerDao())
    val connectivity = ConnectivityMonitor(context)

    private val _status = MutableStateFlow(MeshStatus())
    val status: StateFlow<MeshStatus> = _status.asStateFlow()

    val store = RoomBundleStore(db, selfOrigin = { nodeId })

    val fieldLog = FieldLogger(
        dir = File(context.filesDir, "fieldlogs"),
        node = { nodeId },
        nodeTag = { node.nodeTag },
        protocol = { settings.current.protocol },
        battery = { batteryLevel() },
    ).apply {
        enabled = settings.current.fieldTrial
        session = settings.current.sessionLabel
    }

    val node = MeshNode(
        store = store,
        config = settings::protocolConfig,
        nodeId = nodeId,
        log = fieldLog,
        peers = peers,
        nodeState = nodeState,
    )

    val uploader = GatewayUploader(
        store = store,
        apiBase = { settings.current.apiBase },
        credentials = { credentials.get() },
        log = fieldLog,
    )

    val sosSender = SosSender(this)

    fun updateStatus(transform: (MeshStatus) -> MeshStatus) = _status.update(transform)

    fun onUploadResult(r: UploadResult) {
        if (r is UploadResult.NothingToUpload) return
        updateStatus {
            it.copy(
                lastUploadMs = System.currentTimeMillis(),
                lastUpload = r.describe(),
                uploadError = if (r is UploadResult.Uploaded) null else r.describe(),
            )
        }
    }

    /** Applies settings that live outside AppSettings (field log). Called after every settings change. */
    fun applySettings() {
        val s = settings.current
        fieldLog.enabled = s.fieldTrial
        fieldLog.session = s.sessionLabel
        updateStatus { it.copy(protocol = s.protocol) }
        node.notifyChanged()
    }

    fun batteryLevel(): Double {
        val bm = context.getSystemService(BatteryManager::class.java) ?: return 1.0
        val pct = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
        return if (pct in 0..100) pct / 100.0 else 1.0
    }
}

val Context.graph: MeshGraph get() = (applicationContext as App).graph
