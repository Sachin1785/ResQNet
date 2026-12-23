package net.resqnet.sos

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority

/** One-tap SOS. Works with no network: the SOS is stored and relayed over the BLE mesh. */
class MainActivity : AppCompatActivity() {
    private lateinit var status: TextView

    private val permissions = buildList {
        add(Manifest.permission.ACCESS_FINE_LOCATION)
        if (Build.VERSION.SDK_INT >= 31) {
            add(Manifest.permission.BLUETOOTH_ADVERTISE)
            add(Manifest.permission.BLUETOOTH_SCAN)
            add(Manifest.permission.BLUETOOTH_CONNECT)
        }
        if (Build.VERSION.SDK_INT >= 33) {
            add(Manifest.permission.POST_NOTIFICATIONS)
            add(Manifest.permission.NEARBY_WIFI_DEVICES)
        }
    }.toTypedArray()

    private val request = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { granted ->
        if (granted.values.all { it }) ContextCompat.startForegroundService(this, Intent(this, MeshService::class.java))
        else status.text = "Bluetooth and location permissions are needed to relay SOS messages."
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        status = TextView(this).apply { text = "Mesh relay starting…" }
        val layout = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(48, 96, 48, 48) }
        layout.addView(status)
        for ((label, type) in listOf("Medical SOS" to "medical", "Fire SOS" to "fire", "Trapped / rescue" to "rescue", "Other" to "other")) {
            layout.addView(Button(this).apply { text = label; setOnClickListener { sendSos(type) } })
        }
        setContentView(layout)
        request.launch(permissions)
    }

    @SuppressLint("MissingPermission")
    private fun sendSos(type: String) {
        LocationServices.getFusedLocationProviderClient(this)
            .getCurrentLocation(Priority.PRIORITY_HIGH_ACCURACY, null)
            .addOnSuccessListener { loc ->
                if (loc == null) {
                    status.text = "No GPS fix yet. Move to open sky and try again."
                    return@addOnSuccessListener
                }
                startService(Intent(this, MeshService::class.java)
                    .putExtra(MeshService.EXTRA_SOS_TYPE, type)
                    .putExtra(MeshService.EXTRA_LAT, loc.latitude)
                    .putExtra(MeshService.EXTRA_LNG, loc.longitude))
                status.text = "SOS stored and being relayed. You'll see 'Delivered' when dispatch receives it."
            }
    }
}
