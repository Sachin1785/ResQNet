package net.resqnet.sos.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import net.resqnet.sos.mesh.MeshStatus
import net.resqnet.sos.sos.EmergencyType
import net.resqnet.sos.sos.Severity

@Composable
fun HomeScreen(vm: MainViewModel) {
    val status by vm.status.collectAsStateWithLifecycle()
    val settings by vm.settings.collectAsStateWithLifecycle()
    val sos by vm.sos.collectAsStateWithLifecycle()
    var type by rememberSaveable { mutableStateOf(EmergencyType.MEDICAL) }
    var severity by rememberSaveable { mutableStateOf(EmergencyType.MEDICAL.defaultSeverity) }
    var note by rememberSaveable { mutableStateOf("") }

    Column(
        Modifier.verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        StatusCard(status, relayOn = settings.relayEnabled, onRelay = vm::setRelay)

        Text("What is happening?", style = MaterialTheme.typography.titleMedium)
        EmergencyType.SOS_TYPES.chunked(2).forEach { row ->
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                row.forEach { t ->
                    ChoiceButton(t.label, selected = t == type, modifier = Modifier.weight(1f)) {
                        type = t
                        severity = t.defaultSeverity
                    }
                }
                if (row.size == 1) Spacer(Modifier.weight(1f))
            }
        }

        Text("How serious?", style = MaterialTheme.typography.titleMedium)
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.fillMaxWidth()) {
            Severity.values().forEach { s ->
                ChoiceButton(s.label, selected = s == severity, modifier = Modifier.weight(1f)) { severity = s }
            }
        }

        OutlinedTextField(
            value = note,
            onValueChange = { note = it.take(500) },
            label = { Text("Optional note (people, injuries, landmarks)") },
            modifier = Modifier.fillMaxWidth(),
            minLines = 2,
        )

        Button(
            onClick = { vm.sendSos(type, severity, note) },
            shape = CircleShape,
            colors = ButtonDefaults.buttonColors(containerColor = SosRed),
            modifier = Modifier.size(180.dp).align(Alignment.CenterHorizontally),
            enabled = sos !is SosUiState.Locating,
        ) {
            Text("SOS", fontSize = 44.sp, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.onPrimary)
        }
        Text(
            "Works without internet: phones nearby pass it on until one with internet delivers it.",
            style = MaterialTheme.typography.bodySmall,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth(),
        )

        HorizontalDivider()
        Text("Status update (lower priority)", style = MaterialTheme.typography.titleMedium)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
            EmergencyType.STATUS_TYPES.forEach { t ->
                OutlinedButton(onClick = { vm.sendSos(t, t.defaultSeverity, note) }, modifier = Modifier.weight(1f)) {
                    Text(t.label)
                }
            }
        }
        Spacer(Modifier.height(24.dp))
    }

    SosDialogs(vm, sos)
}

@Composable
private fun ChoiceButton(label: String, selected: Boolean, modifier: Modifier = Modifier, onClick: () -> Unit) {
    if (selected) {
        Button(onClick = onClick, modifier = modifier) { Text(label, maxLines = 1) }
    } else {
        OutlinedButton(onClick = onClick, modifier = modifier) { Text(label, maxLines = 1) }
    }
}

@Composable
private fun StatusCard(s: MeshStatus, relayOn: Boolean, onRelay: (Boolean) -> Unit) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    if (s.serviceRunning) "Mesh relay ON" else "Mesh relay OFF",
                    style = MaterialTheme.typography.titleMedium,
                    color = if (s.serviceRunning) OkGreen else SosRed,
                    modifier = Modifier.weight(1f),
                )
                Switch(checked = relayOn && s.serviceRunning, onCheckedChange = onRelay)
            }
            val net = when {
                s.isGateway -> "Online: GATEWAY (uploads for everyone nearby)"
                s.online && !s.credentialsSet -> "Online, but this phone is not registered (Settings)"
                s.online -> "Online"
                else -> "Offline: relaying over Bluetooth"
            }
            Text(net)
            Text("Neighbours: ${s.neighbours}   Carrying: ${s.carried} (${s.carriedP0} SOS)")
            Text("Battery ${UiFormat.percent(s.battery)} · role: ${s.roleLabel} · gateway score ${UiFormat.score(s.gwScore)}")
            Text("Protocol: ${s.protocol.wireName}" + if (s.awake) " · radio awake" else " · radio sleeping", style = MaterialTheme.typography.bodySmall)
            s.lastContact?.let { Text("Last contact: $it", style = MaterialTheme.typography.bodySmall) }
            s.lastUpload?.let { Text("Last upload: $it", style = MaterialTheme.typography.bodySmall) }
            s.radioError?.let { Text("Radio: $it", style = MaterialTheme.typography.bodySmall, color = WarnAmber) }
            if (!s.serviceRunning) {
                s.serviceError?.let { Text("Relay: $it", style = MaterialTheme.typography.bodySmall, color = WarnAmber) }
            }
        }
    }
}

@Composable
private fun SosDialogs(vm: MainViewModel, sos: SosUiState) {
    when (sos) {
        is SosUiState.Idle -> Unit
        is SosUiState.Locating -> AlertDialog(
            onDismissRequest = {},
            confirmButton = {},
            title = { Text("Getting your location…") },
            text = {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    CircularProgressIndicator(Modifier.size(32.dp))
                    Text("  Stay in the open if you can.")
                }
            },
        )
        is SosUiState.NeedsLocation -> NeedsLocationDialog(vm, sos)
        is SosUiState.Sent -> AlertDialog(
            onDismissRequest = vm::dismissSos,
            confirmButton = { TextButton(onClick = vm::dismissSos) { Text("OK") } },
            title = { Text(if (sos.type.isSos) "SOS stored and being relayed" else "Status stored and being relayed") },
            text = {
                Text(
                    "${sos.type.label} (${sos.priority.name}). Nearby phones will pass it on. " +
                        "The Messages tab shows GATEWAY once dispatch has received it.",
                )
            },
        )
        is SosUiState.Failed -> AlertDialog(
            onDismissRequest = vm::dismissSos,
            confirmButton = { TextButton(onClick = vm::dismissSos) { Text("OK") } },
            title = { Text("Could not store the message") },
            text = { Text(sos.reason) },
        )
    }
}

@Composable
private fun NeedsLocationDialog(vm: MainViewModel, s: SosUiState.NeedsLocation) {
    var lat by remember { mutableStateOf("") }
    var lng by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    AlertDialog(
        onDismissRequest = vm::dismissSos,
        title = { Text("Location unknown") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("${s.reason}. An SOS is never sent with a made-up (0,0) position.")
                s.lastKnown?.let { fix ->
                    Button(onClick = { vm.sendWithLastKnown(s.draft, fix) }, modifier = Modifier.fillMaxWidth()) {
                        Text("Send with last known (${fix.ageMs / 60_000} min old)")
                    }
                }
                OutlinedButton(onClick = { vm.retryLocation(s.draft) }, modifier = Modifier.fillMaxWidth()) {
                    Text("Try GPS again (45 s)")
                }
                Text("Or type coordinates:", style = MaterialTheme.typography.bodySmall)
                OutlinedTextField(value = lat, onValueChange = { lat = it }, label = { Text("Latitude (or \"lat, lng\")") }, singleLine = true)
                OutlinedTextField(value = lng, onValueChange = { lng = it }, label = { Text("Longitude") }, singleLine = true)
                error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            }
        },
        confirmButton = {
            TextButton(onClick = { error = vm.sendWithManualLocation(s.draft, lat, lng) }) { Text("Send with these") }
        },
        dismissButton = { TextButton(onClick = vm::dismissSos) { Text("Cancel") } },
    )
}
