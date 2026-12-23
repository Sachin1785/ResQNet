package net.resqnet.mesh

/**
 * MultiTierAck. A bundle's delivery state, as shown to the person who sent the SOS:
 *  LOCAL_RELAY  a neighbour stored it ("passed on")
 *  RECEIPT      a flooded return receipt from further away came back
 *  GATEWAY      a gateway uploaded it and the server ACKed it ("delivered to dispatch")
 * A GATEWAY ack removes the bundle from every store that learns about it (stops the flood).
 */
enum class AckTier { LOCAL_RELAY, RECEIPT, GATEWAY }

/** Server ACK statuses from POST /api/mesh/sync (backend routes/sos_mesh.py). */
enum class ServerAck { STORED, MERGED, DUPLICATE, REJECTED }

class AckManager(private val store: BundleStore) {
    fun onRelayed(msgId: String) = store.markAcked(msgId, AckTier.LOCAL_RELAY)

    fun onReceipt(msgId: String) = store.markAcked(msgId, AckTier.RECEIPT)

    /** Apply the gateway response. Rejected bundles stay (so a fixed build can retry) but are not re-flooded. */
    fun onServerAcks(acks: Map<String, ServerAck>): List<String> {
        val delivered = mutableListOf<String>()
        for ((id, status) in acks) {
            when (status) {
                ServerAck.STORED, ServerAck.MERGED, ServerAck.DUPLICATE -> {
                    store.markAcked(id, AckTier.GATEWAY)
                    delivered += id
                }
                ServerAck.REJECTED -> store.markAcked(id, AckTier.RECEIPT)
            }
        }
        return delivered
    }

    /** Merge the delivered-id set learned from a peer (ACK flooding). */
    fun mergePeerDelivered(ids: Collection<String>) = ids.forEach { store.markAcked(it, AckTier.GATEWAY) }
}
