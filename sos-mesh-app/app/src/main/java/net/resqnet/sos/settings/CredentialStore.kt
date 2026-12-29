package net.resqnet.sos.settings

import android.content.Context
import android.content.SharedPreferences
import android.util.Log
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Device id + secret for signing POST /api/mesh/sync, kept in EncryptedSharedPreferences
 * (AES-256-GCM values, key in the Android Keystore). Never logged, never exported.
 */
class CredentialStore(private val ctx: Context) {
    private val prefs: SharedPreferences? by lazy { open() }
    private val state = MutableStateFlow(false)

    /** True when credentials are configured. */
    val configured: StateFlow<Boolean> = state.asStateFlow()

    init {
        state.value = get() != null
    }

    fun get(): DeviceCredentials? {
        val p = prefs ?: return null
        val id = p.getString(K_ID, null) ?: return null
        val secret = p.getString(K_SECRET, null) ?: return null
        return CredentialParser.valid(id, secret)
    }

    fun save(c: DeviceCredentials): Boolean {
        val p = prefs ?: return false
        val ok = p.edit().putString(K_ID, c.deviceId).putString(K_SECRET, c.secret).commit()
        state.value = get() != null
        return ok
    }

    fun clear() {
        prefs?.edit()?.clear()?.commit()
        state.value = false
    }

    private fun open(): SharedPreferences? {
        fun create(): SharedPreferences = EncryptedSharedPreferences.create(
            ctx.applicationContext,
            FILE,
            MasterKey.Builder(ctx.applicationContext).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build(),
            EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
            EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
        )
        return try {
            create()
        } catch (e: Exception) {
            // Keystore entry lost (e.g. restored backup on a new phone): start over; the user re-enters the secret.
            Log.w(TAG, "encrypted prefs unreadable, resetting: ${e.javaClass.simpleName}")
            ctx.applicationContext.deleteSharedPreferences(FILE)
            try {
                create()
            } catch (e2: Exception) {
                Log.e(TAG, "encrypted prefs unavailable", e2)
                null
            }
        }
    }

    private companion object {
        const val TAG = "CredentialStore"
        const val FILE = "resqnet_credentials"
        const val K_ID = "device_id"
        const val K_SECRET = "device_secret"
    }
}
