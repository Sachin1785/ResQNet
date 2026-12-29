package net.resqnet.sos.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import net.resqnet.mesh.Priority
import net.resqnet.mesh.Protocol
import net.resqnet.sos.BuildConfig
import net.resqnet.sos.settings.Ablations

@Composable
fun SettingsScreen(vm: MainViewModel, actions: ActivityActions) {
    val settings by vm.settings.collectAsStateWithLifecycle()
    val credentialsSet by vm.credentialsSet.collectAsStateWithLifecycle()

    Column(
        Modifier.verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        CredentialsSection(vm, credentialsSet)
        ApiSection(vm, settings.apiBase)
        ProtocolSection(settings.protocol, vm::setProtocol)
        AblationSection(settings.ablations, enabled = settings.protocol == Protocol.RESQNET, onChange = vm::setAblations)
        FieldTrialSection(vm, settings.fieldTrial, settings.sessionLabel, actions)
        DataSection(vm)
        Text(
            "ResQNet SOS ${BuildConfig.VERSION_NAME} (${if (BuildConfig.DEBUG) "debug" else "release"}) · node ${vm.nodeId} · tag ${vm.nodeTag}",
            style = MaterialTheme.typography.bodySmall,
        )
        Spacer(Modifier.height(24.dp))
    }
}

@Composable
private fun Section(title: String, content: @Composable () -> Unit) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(title, style = MaterialTheme.typography.titleMedium)
            content()
        }
    }
}

@Composable
private fun CredentialsSection(vm: MainViewModel, configured: Boolean) {
    var pasted by remember { mutableStateOf("") }
    var deviceId by remember { mutableStateOf("") }
    var secret by remember { mutableStateOf("") }
    var message by remember { mutableStateOf<String?>(null) }
    Section("Gateway credentials") {
        Text(
            if (configured) "Registered as device \"${vm.credentialDeviceId()}\". This phone uploads SOS messages whenever it has internet."
            else "Not registered. A dispatcher creates a device with POST /api/mesh/devices and gives you its id and secret " +
                "(paste the JSON response, a resqnet://device?id=..&secret=.. link from a QR code, or type them below).",
            style = MaterialTheme.typography.bodySmall,
        )
        OutlinedTextField(
            value = pasted,
            onValueChange = { pasted = it },
            label = { Text("Paste credentials (JSON, link or id:secret)") },
            modifier = Modifier.fillMaxWidth(),
            minLines = 2,
        )
        Button(onClick = {
            message = vm.saveCredentials(pasted) ?: "Saved".also { pasted = "" }
        }) { Text("Save pasted") }
        OutlinedTextField(value = deviceId, onValueChange = { deviceId = it.trim() }, label = { Text("Device id") }, singleLine = true, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(
            value = secret,
            onValueChange = { secret = it.trim() },
            label = { Text("Device secret") },
            singleLine = true,
            visualTransformation = PasswordVisualTransformation(),
            modifier = Modifier.fillMaxWidth(),
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = {
                message = vm.saveCredentials(deviceId, secret) ?: "Saved".also { secret = "" }
            }) { Text("Save") }
            if (configured) OutlinedButton(onClick = { vm.clearCredentials(); message = "Removed" }) { Text("Remove") }
        }
        message?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
    }
}

@Composable
private fun ApiSection(vm: MainViewModel, current: String) {
    var url by rememberSaveable(current) { mutableStateOf(current) }
    var message by remember { mutableStateOf<String?>(null) }
    Section("Backend API") {
        OutlinedTextField(value = url, onValueChange = { url = it }, label = { Text("API base URL") }, singleLine = true, modifier = Modifier.fillMaxWidth())
        Text(
            "Uploads go to <url>/mesh/sync. Build default: ${BuildConfig.RESQNET_API}." +
                if (BuildConfig.DEBUG) " Debug build: http:// allowed." else " Release build: https:// only.",
            style = MaterialTheme.typography.bodySmall,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { message = vm.saveApiBase(url) ?: "Saved" }) { Text("Save") }
            OutlinedButton(onClick = { url = BuildConfig.RESQNET_API; message = vm.saveApiBase(BuildConfig.RESQNET_API) ?: "Reset to default" }) {
                Text("Default")
            }
        }
        message?.let { Text(it, style = MaterialTheme.typography.bodySmall) }
    }
}

@Composable
private fun ProtocolSection(current: Protocol, onSelect: (Protocol) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Section("Forwarding protocol (field trials)") {
        Text(
            "Every phone in a trial must use the same protocol. resqnet = this app's protocol; epidemic, spray_wait and " +
                "flood_hop are the baselines of the comparison.",
            style = MaterialTheme.typography.bodySmall,
        )
        Box {
            OutlinedButton(onClick = { open = true }) { Text(current.wireName) }
            DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
                Protocol.values().forEach { p ->
                    DropdownMenuItem(text = { Text(p.wireName) }, onClick = {
                        onSelect(p)
                        open = false
                    })
                }
            }
        }
    }
}

@Composable
private fun AblationSection(a: Ablations, enabled: Boolean, onChange: ((Ablations) -> Ablations) -> Unit) {
    Section("Ablation switches (resqnet only)") {
        if (!enabled) Text("Only used by the resqnet protocol (acks and duty cycle apply to all).", style = MaterialTheme.typography.bodySmall)
        ToggleRow("Priorities (P0/P1/P2 parameters)", a.priorities, enabled) { v -> onChange { it.copy(priorities = v) } }
        ToggleRow("Copy budget (spray and focus)", a.copyBudget, enabled) { v -> onChange { it.copy(copyBudget = v) } }
        ToggleRow("Gateway score (focus to better-placed phones)", a.gatewayScore, enabled) { v -> onChange { it.copy(gatewayScore = v) } }
        ToggleRow("Priority-aware buffer", a.priorityBuffer, enabled) { v -> onChange { it.copy(priorityBuffer = v) } }
        ToggleRow("Battery roles (LOW_BATTERY)", a.batteryRoles, enabled) { v -> onChange { it.copy(batteryRoles = v) } }
        ToggleRow("Adaptive density", a.adaptiveDensity, enabled) { v -> onChange { it.copy(adaptiveDensity = v) } }
        ToggleRow("Duty cycle (wake schedule)", a.dutyCycle, true) { v -> onChange { it.copy(dutyCycle = v) } }
        ToggleRow("ACK merge (anti-packets)", a.acks, true) { v -> onChange { it.copy(acks = v) } }
    }
}

@Composable
private fun ToggleRow(label: String, checked: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
        Text(label, modifier = Modifier.weight(1f))
        Switch(checked = checked, onCheckedChange = onChange, enabled = enabled)
    }
}

@Composable
private fun FieldTrialSection(vm: MainViewModel, on: Boolean, session: String, actions: ActivityActions) {
    var label by rememberSaveable(session) { mutableStateOf(session) }
    var confirmDelete by remember { mutableStateOf(false) }
    Section("Field-trial mode") {
        ToggleRow("Log every mesh event to CSV", on, true, vm::setFieldTrial)
        OutlinedTextField(
            value = label,
            onValueChange = { label = it },
            label = { Text("Session label (e.g. t3-resqnet-10phones)") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { vm.setSessionLabel(label) }) { Text("Set label") }
            Button(onClick = { vm.exportLogs()?.let(actions.share) }) { Text("Export logs") }
            OutlinedButton(onClick = { confirmDelete = true }) { Text("Delete logs") }
        }
        Text("Test traffic (uses this phone's location; P0 creates incidents on the backend):", style = MaterialTheme.typography.bodySmall)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { vm.generateTraffic(Priority.P0, 5, 200) }) { Text("5 × P0") }
            OutlinedButton(onClick = { vm.generateTraffic(Priority.P1, 10, 200) }) { Text("10 × P1") }
            OutlinedButton(onClick = { vm.generateTraffic(Priority.P2, 10, 900) }) { Text("10 × P2") }
        }
    }
    if (confirmDelete) {
        AlertDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text("Delete all field logs?") },
            text = { Text("Export them first; this cannot be undone.") },
            confirmButton = { TextButton(onClick = { vm.deleteLogs(); confirmDelete = false }) { Text("Delete") } },
            dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } },
        )
    }
}

@Composable
private fun DataSection(vm: MainViewModel) {
    var confirm by remember { mutableStateOf(false) }
    Section("Reset between trials") {
        Text("Clears carried bundles, the delivered-id cache and the peers list on this phone.", style = MaterialTheme.typography.bodySmall)
        OutlinedButton(onClick = { confirm = true }) { Text("Clear mesh data") }
    }
    if (confirm) {
        AlertDialog(
            onDismissRequest = { confirm = false },
            title = { Text("Clear mesh data?") },
            text = { Text("Undelivered SOS messages on this phone will be lost.") },
            confirmButton = { TextButton(onClick = { vm.clearMeshData(); confirm = false }) { Text("Clear") } },
            dismissButton = { TextButton(onClick = { confirm = false }) { Text("Cancel") } },
        )
    }
}
