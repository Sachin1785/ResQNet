package net.resqnet.sos.mesh

import net.resqnet.mesh.Protocol

/** Snapshot of the relay for the UI and the notification. */
data class MeshStatus(
    val serviceRunning: Boolean = false,
    val bluetoothOn: Boolean = false,
    val permissionsOk: Boolean = false,
    val advertisingOk: Boolean = true,
    val online: Boolean = false,
    val credentialsSet: Boolean = false,
    val isGateway: Boolean = false,
    val neighbours: Int = 0,
    val carried: Int = 0,
    val carriedP0: Int = 0,
    val battery: Double = 1.0,
    val lowBattery: Boolean = false,
    val gwScore: Double = 0.0,
    val awake: Boolean = false,
    val protocol: Protocol = Protocol.RESQNET,
    val contacts: Int = 0,
    val lastContact: String? = null,
    val lastUploadMs: Long? = null,
    val lastUpload: String? = null,
    val uploadError: String? = null,
    val radioError: String? = null,
    /** Why the relay service could not start (e.g. Android refused the foreground start); null once it runs. */
    val serviceError: String? = null,
) {
    val roleLabel: String
        get() = when {
            isGateway -> "Gateway"
            lowBattery -> "Low battery (own messages only)"
            else -> "Relay"
        }
}
