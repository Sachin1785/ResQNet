package net.resqnet.sos.data

import kotlinx.coroutines.flow.Flow
import net.resqnet.mesh.Advertisement
import net.resqnet.sos.ble.Neighbour

/** Persists what we know about peers for the Peers screen and the field-trial analysis. */
class PeerRepository(private val dao: PeerDao) {
    private val lock = Any()
    private val lastWrite = HashMap<String, Long>()

    /** Scan results arrive several times a second; persist at most every [minIntervalMs] per peer. */
    fun onSeen(n: Neighbour, minIntervalMs: Long = 5_000) {
        synchronized(lock) {
            val last = lastWrite[n.tag] ?: 0L
            if (n.lastSeenMs - last < minIntervalMs) return
            lastWrite[n.tag] = n.lastSeenMs
            val prev = dao.find(n.tag)
            dao.upsert(
                (prev ?: PeerEntity(
                    tag = n.tag, address = n.address, nodeId = null, firstSeenMs = n.firstSeenMs, lastSeenMs = n.lastSeenMs,
                    rssi = n.rssi, batteryPct = n.advert.batteryPct, flags = flagsOf(n.advert), gwScore = n.advert.gwScore,
                    bundleCount = n.advert.bundleCount,
                )).copy(
                    address = n.address,
                    lastSeenMs = n.lastSeenMs,
                    rssi = n.rssi,
                    batteryPct = n.advert.batteryPct,
                    flags = flagsOf(n.advert),
                    gwScore = n.advert.gwScore,
                    bundleCount = n.advert.bundleCount,
                ),
            )
        }
    }

    fun onContact(tag: String, nodeId: String?, sent: Int, received: Int, result: String, nowMs: Long) {
        synchronized(lock) {
            val prev = dao.find(tag) ?: PeerEntity(
                tag = tag, address = "", nodeId = nodeId, firstSeenMs = nowMs, lastSeenMs = nowMs, rssi = 0,
                batteryPct = 0, flags = 0, gwScore = 0.0, bundleCount = 0,
            )
            dao.upsert(
                prev.copy(
                    nodeId = nodeId ?: prev.nodeId,
                    contacts = prev.contacts + 1,
                    bundlesSent = prev.bundlesSent + sent,
                    bundlesReceived = prev.bundlesReceived + received,
                    lastContactMs = nowMs,
                    lastResult = result,
                ),
            )
        }
    }

    fun observeAll(): Flow<List<PeerEntity>> = dao.observeAll()

    companion object {
        const val FLAG_GATEWAY = 0x01
        const val FLAG_LOW_BATTERY = 0x02
        const val FLAG_P0 = 0x04

        /** Advertisement flags byte (spec section 5). */
        fun flagsOf(a: Advertisement): Int =
            (if (a.isGateway) FLAG_GATEWAY else 0) or (if (a.lowBattery) FLAG_LOW_BATTERY else 0) or (if (a.carryingP0) FLAG_P0 else 0)
    }

    fun clear() = synchronized(lock) {
        lastWrite.clear()
        dao.clear()
    }
}
