package com.example.sosmesh.network

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.util.Log
import com.example.sosmesh.BuildConfig
import com.example.sosmesh.data.SosRepository
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

class GatewayUploader(context: Context) {
    private val connectivityManager = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
    private val repository = SosRepository.getInstance(context)
    private val scope = CoroutineScope(Dispatchers.IO)

    private val networkCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            Log.d("GatewayUploader", "Internet available. Triggering immediate upload.")
            uploadPendingMessages()
        }
    }

    fun startListening() {
        val request = NetworkRequest.Builder()
            .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            .build()
        connectivityManager.registerNetworkCallback(request, networkCallback)
        // Check once on start
        scope.launch {
            uploadPendingMessages()
        }
    }

    fun stopListening() {
        try {
            connectivityManager.unregisterNetworkCallback(networkCallback)
        } catch (e: Exception) {
            Log.e("GatewayUploader", "Error unregistering callback", e)
        }
    }

    private fun uploadPendingMessages() {
        scope.launch {
            val messages = repository.getPendingMessages()
            if (messages.isEmpty()) return@launch

            Log.d("GatewayUploader", "Found ${messages.size} pending messages for upload")
            
            try {
                // backend accepts at most 500 bundles per request (routes/sos_mesh.py MAX_BUNDLES)
              for (chunk in messages.chunked(500)) {
                val request = MeshSyncRequest(BuildConfig.MESH_DEVICE_ID, chunk.map { it.toBundle() })
                val response = ApiClient.instance.syncBundles(request)
                val body = response.body()
                if (response.isSuccessful && body != null && body.success) {
                    // stored / merged / duplicate all mean the backend has the SOS
                    val accepted = body.acks.filter { it.status != "rejected" }
                    accepted.forEach { repository.markDelivered(it.msgId) }
                    body.acks.filter { it.status == "rejected" }.forEach {
                        Log.w("GatewayUploader", "Rejected ${it.msgId}: ${it.reason}")
                    }
                    Log.d("GatewayUploader", "✅ Synced ${accepted.size}/${chunk.size} messages")
                } else {
                    Log.e("GatewayUploader", "❌ Mesh sync failed: HTTP ${response.code()}")
                }
              }
            } catch (e: Exception) {
                Log.e("GatewayUploader", "❌ Error during batch upload", e)
            }
        }
    }
}
