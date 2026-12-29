package net.resqnet.sos.data

import java.util.UUID

/**
 * Stable node id (generated once; it is both Hello.nodeId and the originDeviceId of this phone's
 * bundles) and the persisted gateway score (mesh-core GatewayScore.storedValue / storedTimeSeconds),
 * used to seed GatewayScore after a restart.
 */
class NodeStateRepository(private val dao: NodeStateDao, private val clockMs: () -> Long = System::currentTimeMillis) {
    @Volatile private var cachedId: String? = null

    fun nodeId(): String = cachedId ?: synchronized(this) {
        cachedId ?: (dao.get()?.nodeId ?: UUID.randomUUID().toString().also { id ->
            dao.put(NodeStateEntity(nodeId = id, gwScore = 0.0, gwScoreT = clockMs() / 1000, updatedAtMs = clockMs()))
        }).also { cachedId = it }
    }

    fun saveGatewayScore(value: Double, tSeconds: Long?) {
        if (tSeconds == null) return
        dao.put(NodeStateEntity(nodeId = nodeId(), gwScore = value, gwScoreT = tSeconds, updatedAtMs = clockMs()))
    }

    /** Persisted (value, time of last aging in seconds), or null before the first save. */
    fun lastGatewayScore(): Pair<Double, Long>? = dao.get()?.let { it.gwScore to it.gwScoreT }
}
