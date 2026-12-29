package net.resqnet.sos.gateway

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import net.resqnet.mesh.AckManager
import net.resqnet.mesh.Bundle
import net.resqnet.mesh.FieldEvent
import net.resqnet.mesh.GatewaySync
import net.resqnet.mesh.ServerAck
import net.resqnet.sos.data.RoomBundleStore
import net.resqnet.sos.fieldlog.FieldLogText
import net.resqnet.sos.fieldlog.FieldLogger
import net.resqnet.sos.settings.DeviceCredentials
import java.io.IOException
import java.util.concurrent.ConcurrentHashMap

sealed interface UploadResult {
    data object NothingToUpload : UploadResult
    data object NoCredentials : UploadResult
    data class Uploaded(val sent: Int, val delivered: Int, val rejected: Int) : UploadResult
    data class NetworkError(val message: String) : UploadResult
    data class HttpError(val status: Int) : UploadResult {
        /** 5xx, 408 and 429 are worth retrying; 4xx means bad credentials, clock skew or a bug. */
        override val retryable: Boolean get() = status >= 500 || status == 408 || status == 429
    }

    val retryable: Boolean get() = this is NetworkError

    fun describe(): String = when (this) {
        is NothingToUpload -> "nothing to upload"
        is NoCredentials -> "no device credentials (Settings)"
        is Uploaded -> "uploaded $sent, delivered $delivered" + (if (rejected > 0) ", rejected $rejected" else "")
        is NetworkError -> "network error: $message"
        is HttpError -> when (status) {
            401, 403 -> "HTTP $status: check device id/secret and the phone clock"
            else -> "HTTP $status"
        }
    }
}

/**
 * Gateway upload (spec 4.2 step 5): sends carried bundles to POST {api}/mesh/sync through mesh-core's
 * GatewaySync (device HMAC signature), applies the per-bundle server acks with AckManager (stored,
 * merged, duplicate = delivered, which then spreads to peers through HELLO/ACKS), and remembers
 * rejected ids for this process so they are not re-sent in a loop.
 */
class GatewayUploader(
    private val store: RoomBundleStore,
    private val apiBase: () -> String,
    private val credentials: () -> DeviceCredentials?,
    private val log: FieldLogger,
    private val syncFactory: (apiBase: String, deviceId: String, secret: String) -> GatewaySync =
        { api, id, secret -> GatewaySync(api, id, secret) },
) {
    private val mutex = Mutex()
    private val rejected = ConcurrentHashMap.newKeySet<String>()

    suspend fun uploadOnce(): UploadResult = mutex.withLock {
        withContext(Dispatchers.IO) { uploadLocked() }
    }

    /** Forget rejections (e.g. after the user fixed settings). */
    fun resetRejections() = rejected.clear()

    private fun uploadLocked(): UploadResult {
        val creds = credentials() ?: return UploadResult.NoCredentials
        val pending = store.all()
            .filter { it.msgId !in rejected }
            .sortedWith(compareBy<Bundle>({ it.priority.ordinal }, { it.createdAtMs }))
        if (pending.isEmpty()) return UploadResult.NothingToUpload

        val sync = syncFactory(apiBase(), creds.deviceId, creds.secret)
        var sent = 0
        var delivered = 0
        var refused = 0
        for (chunk in pending.chunked(MAX_BUNDLES)) {
            val bodyBytes = GatewaySync.toJson(creds.deviceId, chunk).toByteArray(Charsets.UTF_8).size
            val res = try {
                sync.sync(chunk)
            } catch (e: IOException) {
                return if (sent > 0) UploadResult.Uploaded(sent, delivered, refused) else UploadResult.NetworkError(e.message ?: e.javaClass.simpleName)
            } catch (e: RuntimeException) {
                return UploadResult.NetworkError(e.message ?: e.javaClass.simpleName)
            }
            if (res.httpStatus != 200) {
                return if (sent > 0) UploadResult.Uploaded(sent, delivered, refused) else UploadResult.HttpError(res.httpStatus)
            }
            sent += chunk.size
            for (b in chunk) {
                log.log(
                    FieldEvent.UPLOADED, msgId = b.msgId, priority = b.priority, bytes = bodyBytes / chunk.size,
                    detail = FieldLogText.detail("http" to res.httpStatus, "batch" to chunk.size, "hops" to b.hopCount),
                )
            }
            for ((id, status) in res.acks) {
                val p = chunk.firstOrNull { it.msgId == id }?.priority
                log.log(FieldEvent.SERVER_ACK, msgId = id, priority = p, detail = status.name.lowercase())
                if (status == ServerAck.REJECTED) {
                    rejected += id
                    refused++
                }
            }
            val newlyDelivered = store.transaction { AckManager(store).onServerAcks(res.acks) }
            delivered += newlyDelivered.size
        }
        return UploadResult.Uploaded(sent, delivered, refused)
    }

    companion object {
        /** backend/routes/sos_mesh.py MAX_BUNDLES */
        const val MAX_BUNDLES = 500
    }
}
