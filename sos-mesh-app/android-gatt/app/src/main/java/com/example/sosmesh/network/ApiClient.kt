package com.example.sosmesh.network

import com.example.sosmesh.BuildConfig
import okhttp3.OkHttpClient
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * Backend URL and gateway credentials come from local.properties (not committed):
 *   resqnet.apiBase=https://<your-host>/api/
 *   resqnet.meshDeviceId=<device id from POST /api/mesh/devices>
 *   resqnet.meshDeviceSecret=<secret returned once by that call>
 */
object ApiClient {
    private val BASE_URL = BuildConfig.RESQNET_API_BASE.let { if (it.endsWith("/")) it else "$it/" }

    val instance: SosApiService by lazy {
        val http = OkHttpClient.Builder()
            .addInterceptor(SigningInterceptor(BuildConfig.MESH_DEVICE_ID, BuildConfig.MESH_DEVICE_SECRET))
            .build()
        val retrofit = Retrofit.Builder()
            .baseUrl(BASE_URL)
            .client(http)
            .addConverterFactory(GsonConverterFactory.create())
            .build()
        retrofit.create(SosApiService::class.java)
    }
}
