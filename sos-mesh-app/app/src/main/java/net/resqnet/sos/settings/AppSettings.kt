package net.resqnet.sos.settings

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import net.resqnet.mesh.Protocol
import net.resqnet.mesh.ProtocolConfig
import net.resqnet.sos.BuildConfig

/** Spec section 6.1 ablation switches; all on by default. */
data class Ablations(
    val priorities: Boolean = true,
    val copyBudget: Boolean = true,
    val gatewayScore: Boolean = true,
    val priorityBuffer: Boolean = true,
    val batteryRoles: Boolean = true,
    val adaptiveDensity: Boolean = true,
    val dutyCycle: Boolean = true,
    val acks: Boolean = true,
)

data class SettingsSnapshot(
    val apiBase: String = BuildConfig.RESQNET_API,
    val protocol: Protocol = Protocol.RESQNET,
    val ablations: Ablations = Ablations(),
    val fieldTrial: Boolean = false,
    val sessionLabel: String = "trial",
    val relayEnabled: Boolean = true,
) {
    fun toProtocolConfig(): ProtocolConfig = protocolConfigFor(protocol, ablations)
}

/**
 * Maps the Settings choices onto mesh-core's ProtocolConfig: section 2 defaults for the protocol
 * ([ProtocolConfig.forProtocol]) plus the section 6.1 switches (mesh-core applies most of them to RESQNET only).
 */
fun protocolConfigFor(protocol: Protocol, a: Ablations): ProtocolConfig = ProtocolConfig.forProtocol(protocol).copy(
    priorities = a.priorities,
    copyBudgetOn = a.copyBudget,
    gatewayScoreOn = a.gatewayScore,
    priorityBuffer = a.priorityBuffer,
    batteryRoles = a.batteryRoles,
    adaptiveDensity = a.adaptiveDensity,
    dutyCycleOn = a.dutyCycle,
    acks = a.acks,
)

/** Validation for the API base URL entered in Settings. Returns an error message or null if valid. */
object ApiUrlRules {
    fun validate(url: String, allowCleartext: Boolean = BuildConfig.DEBUG): String? {
        val u = url.trim()
        if (u.isEmpty()) return "URL is empty"
        val isHttps = u.startsWith("https://", ignoreCase = true)
        val isHttp = u.startsWith("http://", ignoreCase = true)
        if (!isHttps && !isHttp) return "URL must start with https://"
        if (isHttp && !allowCleartext) return "Release builds only allow https://"
        val host = u.substringAfter("://").substringBefore('/').substringBefore(':')
        if (host.isBlank()) return "URL has no host"
        return null
    }

    /** Stored without a trailing slash; GatewaySync appends /mesh/sync. */
    fun normalize(url: String): String = url.trim().trimEnd('/')
}

/** Non-secret preferences (plain SharedPreferences). Secrets live in [CredentialStore]. */
class AppSettings(ctx: Context) {
    private val prefs: SharedPreferences = ctx.applicationContext.getSharedPreferences("resqnet_settings", Context.MODE_PRIVATE)
    private val state = MutableStateFlow(read())
    val flow: StateFlow<SettingsSnapshot> = state.asStateFlow()

    val current: SettingsSnapshot get() = state.value

    fun protocolConfig(): ProtocolConfig = cachedConfig.let { (snap, cfg) ->
        if (snap === state.value) cfg else state.value.toProtocolConfig().also { cachedConfig = state.value to it }
    }

    @Volatile private var cachedConfig: Pair<SettingsSnapshot, ProtocolConfig> = state.value to state.value.toProtocolConfig()

    fun update(transform: (SettingsSnapshot) -> SettingsSnapshot) {
        synchronized(this) {
            val next = transform(state.value)
            write(next)
            state.value = next
        }
    }

    private fun read(): SettingsSnapshot {
        val d = SettingsSnapshot()
        return SettingsSnapshot(
            apiBase = prefs.getString(K_API, null)?.takeIf { it.isNotBlank() } ?: d.apiBase,
            protocol = prefs.getString(K_PROTOCOL, null)?.let { name -> Protocol.values().firstOrNull { it.name == name } } ?: d.protocol,
            ablations = Ablations(
                priorities = prefs.getBoolean("abl_priorities", true),
                copyBudget = prefs.getBoolean("abl_copy_budget", true),
                gatewayScore = prefs.getBoolean("abl_gateway_score", true),
                priorityBuffer = prefs.getBoolean("abl_priority_buffer", true),
                batteryRoles = prefs.getBoolean("abl_battery_roles", true),
                adaptiveDensity = prefs.getBoolean("abl_adaptive_density", true),
                dutyCycle = prefs.getBoolean("abl_duty_cycle", true),
                acks = prefs.getBoolean("abl_acks", true),
            ),
            fieldTrial = prefs.getBoolean(K_FIELD_TRIAL, false),
            sessionLabel = prefs.getString(K_SESSION, null) ?: d.sessionLabel,
            relayEnabled = prefs.getBoolean(K_RELAY, true),
        )
    }

    private fun write(s: SettingsSnapshot) {
        prefs.edit()
            .putString(K_API, s.apiBase)
            .putString(K_PROTOCOL, s.protocol.name)
            .putBoolean("abl_priorities", s.ablations.priorities)
            .putBoolean("abl_copy_budget", s.ablations.copyBudget)
            .putBoolean("abl_gateway_score", s.ablations.gatewayScore)
            .putBoolean("abl_priority_buffer", s.ablations.priorityBuffer)
            .putBoolean("abl_battery_roles", s.ablations.batteryRoles)
            .putBoolean("abl_adaptive_density", s.ablations.adaptiveDensity)
            .putBoolean("abl_duty_cycle", s.ablations.dutyCycle)
            .putBoolean("abl_acks", s.ablations.acks)
            .putBoolean(K_FIELD_TRIAL, s.fieldTrial)
            .putString(K_SESSION, s.sessionLabel)
            .putBoolean(K_RELAY, s.relayEnabled)
            .apply()
    }

    private companion object {
        const val K_API = "api_base"
        const val K_PROTOCOL = "protocol"
        const val K_FIELD_TRIAL = "field_trial"
        const val K_SESSION = "session_label"
        const val K_RELAY = "relay_enabled"
    }
}
