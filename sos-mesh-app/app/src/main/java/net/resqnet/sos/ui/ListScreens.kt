package net.resqnet.sos.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.delay
import net.resqnet.sos.data.MessageRow
import net.resqnet.sos.data.PeerEntity
import net.resqnet.sos.data.PeerRepository
import net.resqnet.sos.sos.EmergencyType

/** Re-reads the clock every few seconds so "x min ago" labels stay current. */
@Composable
private fun rememberNow(periodMs: Long = 5_000): Long {
    var now by remember { mutableLongStateOf(System.currentTimeMillis()) }
    LaunchedEffect(periodMs) {
        while (true) {
            delay(periodMs)
            now = System.currentTimeMillis()
        }
    }
    return now
}

@Composable
fun MessagesScreen(vm: MainViewModel) {
    val rows by vm.messages.collectAsStateWithLifecycle()
    val now = rememberNow()
    if (rows.isEmpty()) {
        EmptyState("No messages yet. Your SOS messages and the ones this phone carries for others appear here.")
        return
    }
    LazyColumn(Modifier.fillMaxSize(), contentPadding = androidx.compose.foundation.layout.PaddingValues(12.dp)) {
        items(rows, key = { it.msgId }) { m -> MessageCard(m, now) }
    }
}

@Composable
private fun MessageCard(m: MessageRow, now: Long) {
    val color = when (m.priority) {
        "P0" -> SosRed
        "P1" -> WarnAmber
        else -> Color.Gray
    }
    Card(
        Modifier.fillMaxWidth().padding(vertical = 4.dp),
        colors = if (m.own) CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.secondaryContainer) else CardDefaults.cardColors(),
    ) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Row {
                Text(m.priority, color = color, fontWeight = FontWeight.Bold)
                Text("  " + EmergencyType.labelFor(m.type), fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                Text(if (m.own) "mine" else "relaying", style = MaterialTheme.typography.labelSmall)
            }
            Text(UiFormat.deliveryLabel(m.state, m.tier, m.own), style = MaterialTheme.typography.bodyMedium)
            Text(
                "hops ${m.hopCount}/${m.ttl} · copies ${m.copies} · ${m.severity ?: "-"} · ${UiFormat.ago(m.createdAtMs, now)}",
                style = MaterialTheme.typography.bodySmall,
            )
            Text(UiFormat.coords(m.lat, m.lng), style = MaterialTheme.typography.bodySmall)
            m.text?.takeIf { it.isNotBlank() }?.let { Text(it.take(160), style = MaterialTheme.typography.bodySmall) }
        }
    }
}

@Composable
fun PeersScreen(vm: MainViewModel) {
    val peers by vm.peers.collectAsStateWithLifecycle()
    val now = rememberNow()
    Column(Modifier.fillMaxSize()) {
        Text(
            "This phone: tag ${vm.nodeTag} · node ${vm.nodeId.take(8)}…",
            style = MaterialTheme.typography.bodySmall,
            modifier = Modifier.padding(12.dp),
        )
        if (peers.isEmpty()) {
            EmptyState("No phones seen yet. Other phones running ResQNet SOS appear here when in Bluetooth range.")
            return@Column
        }
        LazyColumn(Modifier.fillMaxSize(), contentPadding = androidx.compose.foundation.layout.PaddingValues(12.dp)) {
            items(peers, key = { it.tag }) { p -> PeerCard(p, now) }
        }
    }
}

@Composable
private fun PeerCard(p: PeerEntity, now: Long) {
    val inRange = now - p.lastSeenMs < 30_000
    Card(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Row {
                Text("tag ${p.tag}", fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                Text(if (inRange) "in range" else "away", color = if (inRange) OkGreen else Color.Gray)
            }
            val roles = buildList {
                if (p.flags and PeerRepository.FLAG_GATEWAY != 0) add("GATEWAY")
                if (p.flags and PeerRepository.FLAG_LOW_BATTERY != 0) add("LOW BATTERY")
                if (p.flags and PeerRepository.FLAG_P0 != 0) add("carrying SOS")
            }
            if (roles.isNotEmpty()) Text(roles.joinToString(" · "), color = SosRed, style = MaterialTheme.typography.labelMedium)
            Text(
                "RSSI ${p.rssi} dBm · battery ${p.batteryPct}% · gw score ${UiFormat.score(p.gwScore)} · ${p.bundleCount} bundles",
                style = MaterialTheme.typography.bodySmall,
            )
            Text(
                "contacts ${p.contacts} · sent ${p.bundlesSent} · received ${p.bundlesReceived} · seen ${UiFormat.ago(p.lastSeenMs, now)}",
                style = MaterialTheme.typography.bodySmall,
            )
            p.lastResult?.let { Text("last: $it", style = MaterialTheme.typography.bodySmall) }
            p.nodeId?.let { Text("node $it", style = MaterialTheme.typography.labelSmall) }
        }
    }
}

@Composable
fun EmptyState(text: String) {
    Text(text, modifier = Modifier.padding(24.dp), style = MaterialTheme.typography.bodyMedium)
}
