package net.resqnet.sos.ui

import android.app.Application
import android.content.Intent
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import net.resqnet.mesh.Priority
import net.resqnet.mesh.Protocol
import net.resqnet.sos.ble.BlePermissions
import net.resqnet.sos.data.MessageRow
import net.resqnet.sos.data.PeerEntity
import net.resqnet.sos.fieldlog.LogExporter
import net.resqnet.sos.graph
import net.resqnet.sos.mesh.MeshStatus
import net.resqnet.sos.service.MeshService
import net.resqnet.sos.settings.Ablations
import net.resqnet.sos.settings.ApiUrlRules
import net.resqnet.sos.settings.CredentialParser
import net.resqnet.sos.settings.SettingsSnapshot
import net.resqnet.sos.sos.EmergencyType
import net.resqnet.sos.sos.Fix
import net.resqnet.sos.sos.LocationProvider
import net.resqnet.sos.sos.LocationValidator
import net.resqnet.sos.sos.Severity
import net.resqnet.sos.sos.SosSender
import net.resqnet.sos.sos.SosSender.Result

/** What the person asked to send, kept while we look for a location. */
data class SosDraft(val type: EmergencyType, val severity: Severity, val note: String)

sealed interface SosUiState {
    data object Idle : SosUiState
    data class Locating(val draft: SosDraft) : SosUiState

    /** No usable GPS fix: ask the person (use last known, type coordinates, retry or cancel). Never sends (0,0). */
    data class NeedsLocation(val draft: SosDraft, val reason: String, val lastKnown: Fix?) : SosUiState
    data class Sent(val type: EmergencyType, val msgId: String, val priority: Priority) : SosUiState
    data class Failed(val reason: String) : SosUiState
}

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val graph = app.graph
    private val location = LocationProvider(app)

    val status: StateFlow<MeshStatus> = graph.status
    val settings: StateFlow<SettingsSnapshot> = graph.settings.flow
    val credentialsSet: StateFlow<Boolean> = graph.credentials.configured
    val nodeId: String = graph.nodeId
    val nodeTag: String = graph.node.nodeTag

    val messages: StateFlow<List<MessageRow>> =
        graph.store.observeMessages().stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())
    val peers: StateFlow<List<PeerEntity>> =
        graph.peers.observeAll().stateIn(viewModelScope, SharingStarted.WhileSubscribed(5_000), emptyList())

    private val _sos = MutableStateFlow<SosUiState>(SosUiState.Idle)
    val sos: StateFlow<SosUiState> = _sos.asStateFlow()

    private val _toast = MutableStateFlow<String?>(null)
    val toast: StateFlow<String?> = _toast.asStateFlow()

    fun consumeToast() {
        _toast.value = null
    }

    // ---- SOS -----------------------------------------------------------------------------------------

    fun sendSos(type: EmergencyType, severity: Severity, note: String, timeoutMs: Long = 15_000) {
        val draft = SosDraft(type, severity, note)
        if (!BlePermissions.hasLocation(getApplication())) {
            _sos.value = SosUiState.NeedsLocation(draft, "Location permission not granted", null)
            return
        }
        _sos.value = SosUiState.Locating(draft)
        viewModelScope.launch {
            val fix = location.currentFix(timeoutMs)
            if (fix != null && fix.verdict == LocationValidator.Verdict.VALID) {
                send(draft, fix.lat, fix.lng, null)
                return@launch
            }
            val last = location.lastKnown()?.takeIf {
                LocationValidator.validate(it.lat, it.lng, it.accuracyM, ageMs = null) == LocationValidator.Verdict.VALID
            }
            val reason = fix?.let { LocationValidator.describe(it.verdict) } ?: "No GPS fix yet"
            _sos.value = SosUiState.NeedsLocation(draft, reason, last)
        }
    }

    fun retryLocation(draft: SosDraft) = sendSos(draft.type, draft.severity, draft.note, timeoutMs = 45_000)

    fun sendWithLastKnown(draft: SosDraft, fix: Fix) {
        val minutes = fix.ageMs / 60_000
        send(draft, fix.lat, fix.lng, "[location: last known fix, $minutes min old]")
    }

    /** Returns an error message, or null when sent. */
    fun sendWithManualLocation(draft: SosDraft, latText: String, lngText: String): String? {
        val parsed = LocationValidator.parseManual(latText, lngText) ?: return "Enter valid coordinates (not 0,0)"
        send(draft, parsed.first, parsed.second, "[location: entered by hand]")
        return null
    }

    fun dismissSos() {
        _sos.value = SosUiState.Idle
    }

    private fun send(draft: SosDraft, lat: Double, lng: Double, locationNote: String?) {
        viewModelScope.launch {
            val r = withContext(Dispatchers.IO) {
                graph.sosSender.send(draft.type, draft.severity, draft.note, lat, lng, locationNote)
            }
            _sos.value = when (r) {
                is Result.Stored -> SosUiState.Sent(draft.type, r.bundle.msgId, r.bundle.priority)
                is Result.Refused -> SosUiState.Failed(r.reason)
            }
            if (r is Result.Stored && !MeshService.running && graph.settings.current.relayEnabled) {
                MeshService.start(getApplication())
            }
        }
    }

    // ---- relay ---------------------------------------------------------------------------------------

    fun setRelay(on: Boolean) {
        graph.settings.update { it.copy(relayEnabled = on) }
        if (on) {
            if (!MeshService.start(getApplication())) _toast.value = "Grant Bluetooth permissions first"
        } else {
            MeshService.stop(getApplication())
        }
    }

    // ---- settings ------------------------------------------------------------------------------------

    /** Returns an error message, or null when saved. */
    fun saveApiBase(url: String): String? {
        ApiUrlRules.validate(url)?.let { return it }
        graph.settings.update { it.copy(apiBase = ApiUrlRules.normalize(url)) }
        graph.uploader.resetRejections()
        graph.node.requestUpload()
        return null
    }

    /** Returns an error message, or null when saved. */
    fun saveCredentials(text: String): String? {
        val c = CredentialParser.parse(text) ?: return "Could not read a device id and secret from that text"
        return if (graph.credentials.save(c)) null else "Secure storage is not available on this phone"
    }

    fun saveCredentials(deviceId: String, secret: String): String? {
        val c = CredentialParser.valid(deviceId, secret) ?: return "Device id and secret must be non-empty, without spaces"
        return if (graph.credentials.save(c)) null else "Secure storage is not available on this phone"
    }

    fun clearCredentials() = graph.credentials.clear()

    fun credentialDeviceId(): String? = graph.credentials.get()?.deviceId

    fun setProtocol(p: Protocol) = graph.settings.update { it.copy(protocol = p) }

    fun setAblations(transform: (Ablations) -> Ablations) = graph.settings.update { it.copy(ablations = transform(it.ablations)) }

    fun setFieldTrial(on: Boolean) = graph.settings.update { it.copy(fieldTrial = on) }

    fun setSessionLabel(label: String) = graph.settings.update { it.copy(sessionLabel = label.trim().ifEmpty { "trial" }) }

    fun exportLogs(): Intent? {
        graph.fieldLog.flush()
        val intent = LogExporter.shareIntent(getApplication(), graph.fieldLog.files())
        if (intent == null) _toast.value = "No field logs yet (turn on field-trial mode)"
        return intent
    }

    fun logFileCount(): Int = graph.fieldLog.files().size

    fun deleteLogs() {
        graph.fieldLog.deleteAll()
        _toast.value = "Field logs deleted"
    }

    /** Field-trial traffic at the current location (or a fixed test point if none). */
    fun generateTraffic(priority: Priority, count: Int, bodyBytes: Int) {
        viewModelScope.launch {
            val fix = if (BlePermissions.hasLocation(getApplication())) location.currentFix(10_000) ?: location.lastKnown() else null
            val (lat, lng) = fix?.takeIf { it.verdict == LocationValidator.Verdict.VALID }?.let { it.lat to it.lng } ?: (TEST_LAT to TEST_LNG)
            val n = withContext(Dispatchers.IO) { graph.sosSender.generateTestTraffic(count, priority, lat, lng, bodyBytes) }
            _toast.value = "Created $n ${priority.name} test bundles"
        }
    }

    fun clearMeshData() {
        viewModelScope.launch(Dispatchers.IO) {
            graph.store.clearAll()
            graph.peers.clear()
            _toast.value = "Stored bundles, acks and peers cleared"
        }
    }

    private companion object {
        // Used only for generated field-trial traffic when the phone has no fix (indoor trials).
        const val TEST_LAT = 19.0760
        const val TEST_LNG = 72.8777
    }
}
