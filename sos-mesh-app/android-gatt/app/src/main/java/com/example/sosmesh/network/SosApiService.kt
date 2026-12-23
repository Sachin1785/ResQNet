package com.example.sosmesh.network

import com.example.sosmesh.data.SosMessage
import com.google.gson.annotations.SerializedName
import retrofit2.Response
import retrofit2.http.Body
import retrofit2.http.POST

interface SosApiService {
    /** Single message, legacy format (backend: POST /api/sosmesh, signed). */
    @POST("sosmesh")
    suspend fun sendSos(@Body message: SosMessage): Response<Void>

    /** Batch of bundles (backend: POST /api/mesh/sync, signed). One ack per bundle. */
    @POST("mesh/sync")
    suspend fun syncBundles(@Body request: MeshSyncRequest): Response<MeshSyncResponse>
}

data class MeshBundle(
    @SerializedName("msg_id") val msgId: String,
    @SerializedName("priority") val priority: String = "P0",
    @SerializedName("origin_ts") val originTs: Long,
    @SerializedName("lat") val lat: Double,
    @SerializedName("lng") val lng: Double,
    @SerializedName("type") val type: String,
    @SerializedName("severity") val severity: String,
    @SerializedName("name") val name: String?,
    @SerializedName("text") val text: String?,
    @SerializedName("hop_count") val hopCount: Int,
    @SerializedName("ttl") val ttl: Int,
)

data class MeshSyncRequest(
    @SerializedName("gateway_id") val gatewayId: String,
    @SerializedName("bundles") val bundles: List<MeshBundle>,
)

data class MeshAck(
    @SerializedName("msg_id") val msgId: String,
    @SerializedName("status") val status: String,   // stored | merged | duplicate | rejected
    @SerializedName("reason") val reason: String?,
)

data class MeshSyncResponse(
    @SerializedName("success") val success: Boolean,
    @SerializedName("acks") val acks: List<MeshAck>,
)

/** App incident labels (res/values/strings.xml incident_types) -> backend type and severity. */
private val EMERGENCY_TO_TYPE = mapOf(
    "Medical Emergency" to ("medical" to "critical"),
    "Fire" to ("fire" to "critical"),
    "Accident" to ("accident" to "high"),
    "Natural Disaster" to ("natural_disaster" to "critical"),
    "Security Threat" to ("security" to "high"),
    "Lost/Stranded" to ("other" to "high"),
    "Other Emergency" to ("other" to "medium"),
)

fun SosMessage.toBundle(): MeshBundle {
    val (type, severity) = EMERGENCY_TO_TYPE[emergency] ?: ("other" to "high")
    return MeshBundle(
        msgId = msgId,
        originTs = timestamp,
        lat = latitude,
        lng = longitude,
        type = type,
        severity = severity,
        name = name,
        text = "$emergency reported by $name",
        hopCount = hop,
        ttl = ttl,
    )
}
