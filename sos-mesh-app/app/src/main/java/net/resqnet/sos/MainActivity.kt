package net.resqnet.sos

import android.bluetooth.BluetoothAdapter
import android.content.Intent
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import net.resqnet.sos.ble.BlePermissions
import net.resqnet.sos.service.MeshService
import net.resqnet.sos.ui.ActivityActions
import net.resqnet.sos.ui.MainViewModel
import net.resqnet.sos.ui.MeshApp
import net.resqnet.sos.ui.ResQNetTheme

/**
 * Single activity. Asks for the Bluetooth (and location) permissions, starts the relay service when
 * they are granted, and hosts the Compose UI. Also opened by resqnet-sos://report from the web app.
 */
class MainActivity : ComponentActivity() {
    private val vm: MainViewModel by viewModels()
    private var permissionsMissing by mutableStateOf(false)

    private val permissionRequest = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        refreshPermissions()
        if (!permissionsMissing) startRelayIfEnabled()
        else Toast.makeText(this, "Without Bluetooth permissions this phone cannot relay SOS messages.", Toast.LENGTH_LONG).show()
    }

    private val enableBluetooth = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        startRelayIfEnabled(askBluetooth = false)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        refreshPermissions()
        val actions = ActivityActions(
            requestPermissions = ::askPermissions,
            enableBluetooth = ::requestBluetoothOn,
            share = { intent -> startActivity(intent) },
            missingPermissions = { permissionsMissing },
        )
        setContent {
            ResQNetTheme { MeshApp(vm, actions) }
        }
        if (savedInstanceState == null) {
            if (permissionsMissing) askPermissions() else startRelayIfEnabled()
        }
    }

    override fun onResume() {
        super.onResume()
        refreshPermissions()
        graph.connectivity.refresh()
    }

    private fun refreshPermissions() {
        permissionsMissing = !BlePermissions.hasRequired(this)
    }

    private fun askPermissions() {
        permissionRequest.launch(BlePermissions.requested().toTypedArray())
    }

    private fun requestBluetoothOn() {
        try {
            enableBluetooth.launch(Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE))
        } catch (e: SecurityException) {
            askPermissions()
        } catch (e: Exception) {
            Toast.makeText(this, "Turn Bluetooth on in the system settings.", Toast.LENGTH_LONG).show()
        }
    }

    private fun startRelayIfEnabled(askBluetooth: Boolean = true) {
        if (!graph.settings.current.relayEnabled || MeshService.running) return
        if (askBluetooth && !BlePermissions.bluetoothOn(this)) requestBluetoothOn()
        MeshService.start(this) // runs with Bluetooth off too and picks up when it is switched on
    }
}
