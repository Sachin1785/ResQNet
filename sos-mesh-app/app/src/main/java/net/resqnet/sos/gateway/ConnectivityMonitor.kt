package net.resqnet.sos.gateway

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Tracks whether the default network has validated internet (NET_CAPABILITY_VALIDATED), which is
 * what makes this phone a gateway. A captive portal or a Wi-Fi without uplink does not count.
 */
class ConnectivityMonitor(ctx: Context) {
    private val cm = ctx.applicationContext.getSystemService(ConnectivityManager::class.java)
    private val state = MutableStateFlow(checkNow())
    val online: StateFlow<Boolean> = state.asStateFlow()
    private var registered = false

    private val callback = object : ConnectivityManager.NetworkCallback() {
        override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
            state.value = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
                caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
        }

        override fun onLost(network: Network) {
            state.value = checkNow()
        }

        override fun onUnavailable() {
            state.value = false
        }
    }

    @Synchronized
    fun start() {
        if (registered || cm == null) return
        try {
            cm.registerDefaultNetworkCallback(callback)
            registered = true
        } catch (e: Exception) {
            // Too many callbacks or missing ACCESS_NETWORK_STATE: fall back to polling in checkNow().
        }
        state.value = checkNow()
    }

    @Synchronized
    fun stop() {
        if (!registered) return
        try {
            cm?.unregisterNetworkCallback(callback)
        } catch (_: Exception) {
        }
        registered = false
    }

    fun checkNow(): Boolean {
        val m = cm ?: return false
        val caps = m.getNetworkCapabilities(m.activeNetwork) ?: return false
        return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
            caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
    }

    /** For the polling loop when no callback could be registered. */
    fun refresh() {
        state.value = checkNow()
    }
}
