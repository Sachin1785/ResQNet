package net.resqnet.sos.mesh

/** What the receiving side did with a bundle written to its BUNDLE characteristic. */
enum class WriteResult { STORED, REFUSED }

/**
 * Client side of one GATT contact (spec section 5): read HELLO, read ACKS, write bundles.
 * Implemented over BLE by GattClientSession; tests use an in-memory fake. Failures throw.
 */
interface PeerLink {
    suspend fun readHello(): ByteArray
    suspend fun readAcks(): ByteArray
    suspend fun writeBundle(payload: ByteArray): WriteResult
}

/** Radio context of a contact, measured by the scanner. */
data class ContactContext(
    val peerTag: String,
    val rssi: Int?,
    val neighbourCount: Int,
    val contactSeconds: Int,
    val deadlineMs: Long,
    val mtu: Int = 23,
    /** Run the 4.1 score update in this session (false for later GATT sessions of the same radio contact). */
    val updateScore: Boolean = true,
)

data class ContactOutcome(
    val peerNodeId: String?,
    val peerIsGateway: Boolean,
    val sent: Int,
    val refused: Int,
    val planned: Int,
    val bytes: Long,
    val acksMerged: Int,
    val error: String? = null,
    /** The gateway score was updated from this peer's Hello (4.2 step 3). */
    val scoreUpdated: Boolean = false,
) {
    val success: Boolean get() = error == null
}
