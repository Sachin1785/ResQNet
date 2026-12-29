package net.resqnet.sos.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle

private enum class Tab(val label: String, val icon: ImageVector) {
    HOME("SOS", Icons.Filled.Home),
    MESSAGES("Messages", Icons.AutoMirrored.Filled.List),
    PEERS("Peers", Icons.Filled.Person),
    SETTINGS("Settings", Icons.Filled.Settings),
}

/** Things only the Activity can do (permission prompts, system dialogs, share sheet). */
class ActivityActions(
    val requestPermissions: () -> Unit,
    val enableBluetooth: () -> Unit,
    val share: (android.content.Intent) -> Unit,
    val missingPermissions: () -> Boolean,
)

@Composable
fun MeshApp(vm: MainViewModel, actions: ActivityActions) {
    var tab by rememberSaveable { mutableIntStateOf(0) }
    val status by vm.status.collectAsStateWithLifecycle()
    val toast by vm.toast.collectAsStateWithLifecycle()
    val snackbar = remember { SnackbarHostState() }

    LaunchedEffect(toast) {
        toast?.let {
            snackbar.showSnackbar(it)
            vm.consumeToast()
        }
    }

    Scaffold(
        snackbarHost = { SnackbarHost(snackbar) },
        bottomBar = {
            NavigationBar {
                Tab.values().forEachIndexed { i, t ->
                    NavigationBarItem(
                        selected = tab == i,
                        onClick = { tab = i },
                        icon = { Icon(t.icon, contentDescription = t.label) },
                        label = { Text(t.label) },
                    )
                }
            }
        },
    ) { padding ->
        Column(Modifier.fillMaxSize().padding(padding)) {
            if (actions.missingPermissions()) {
                Banner(
                    text = "Bluetooth permissions are needed to relay SOS messages without internet.",
                    action = "Grant",
                    onAction = actions.requestPermissions,
                )
            } else if (status.serviceRunning && !status.bluetoothOn) {
                Banner(text = "Bluetooth is off: this phone cannot relay messages.", action = "Turn on", onAction = actions.enableBluetooth)
            }
            when (Tab.values()[tab]) {
                Tab.HOME -> HomeScreen(vm)
                Tab.MESSAGES -> MessagesScreen(vm)
                Tab.PEERS -> PeersScreen(vm)
                Tab.SETTINGS -> SettingsScreen(vm, actions)
            }
        }
    }
}

@Composable
fun Banner(text: String, action: String, onAction: () -> Unit) {
    Card(
        modifier = Modifier.fillMaxWidth().padding(8.dp),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer),
    ) {
        Column(Modifier.padding(12.dp)) {
            Text(text, color = MaterialTheme.colorScheme.onErrorContainer)
            Button(onClick = onAction, modifier = Modifier.padding(top = 8.dp)) { Text(action) }
        }
    }
}
