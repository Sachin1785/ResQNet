# SOS Mesh protocol v2 (normative spec)

This document is the single source of truth for the ResQNet SOS mesh protocol. Three implementations
must follow it exactly and use the constants below with the same names:

| Implementation | Location |
|---|---|
| Kotlin library (used by the Android app) | `sos-mesh-app/mesh-core/` |
| Python simulator | `sim/mesh/` |
| ONE simulator router | `sos-mesh-research/one/ResQNetGossipRouter.java` |

If an implementation needs to deviate (for example ONE's connection model), the deviation is written
down in that implementation's README under "Deviations from SOS_MESH_PROTOCOL_V2".

v1 (the gossip protocol described in `docs/SOS_MESH.md`) stays available as protocol `gossip_v1` in the
simulator so earlier numbers can be reproduced.

---

## 1. Concepts

- **Node**: a phone. A **gateway** is a node that currently has internet and uploads to
  `POST /api/mesh/sync`. In simulation, gateways are fixed nodes chosen at start; on a phone, a node is a
  gateway while it has a validated internet connection.
- **Bundle**: one message. Delivered = received by any gateway (simulation) or acknowledged by the server
  with `stored | merged | duplicate` (phone).
- **Contact**: two nodes within radio range. Contacts are symmetric; each side runs the sender rules
  (section 4) towards the other in the same contact.
- **Priority classes**: `P0` SOS / casualty, `P1` status ("I'm safe", "need water"), `P2` bulk (photos, logs).

## 2. Constants (defaults)

All are configurable; these are the defaults used in every experiment unless a sweep varies them.

| Name | Value | Meaning |
|---|---|---|
| `TTL_HOPS` | P0 12, P1 6, P2 3 | Max hop count. A bundle with `hop_count >= ttl` is not forwarded (it may still be handed to a gateway). |
| `LIFETIME_S` | P0 21600, P1 10800, P2 3600 | Bundle is dropped `LIFETIME_S` after `created_at`. |
| `COPY_BUDGET` | P0 32, P1 8, P2 4 | Initial copy count `L` (section 4.4). |
| `BASE_FORWARD_P` | P0 1.0, P1 0.6, P2 0.3 | Base forwarding probability (section 4.5). |
| `DENSITY_KNEE` | 3 | Neighbour count above which the forward probability shrinks. |
| `BATTERY_RELAY_MIN` | 0.20 | Below this battery level a node enters the `LOW_BATTERY` role (section 4.3). |
| `BURST_CONTACT_S` | 30 | A P2 bundle moves only in a contact that has lasted at least this long. |
| `GW_P_INIT` | 0.75 | Gateway-score boost on meeting a gateway. |
| `GW_BETA` | 0.25 | Gateway-score transitivity factor. |
| `GW_GAMMA` | 0.98 | Gateway-score aging factor per `GW_AGING_UNIT_S`. |
| `GW_AGING_UNIT_S` | 30 | Aging time unit. |
| `FOCUS_DELTA` | 0.10 | A single remaining copy is handed over only to a peer whose gateway score is higher by at least this. |
| `BUFFER_CAPACITY` | 200 bundles | Store size (count). Phones may additionally cap bytes; the count rule still applies. |
| `ACK_CACHE` | 2000 ids | Delivered-ids set size kept per node (oldest evicted first). |
| `DUTY_PERIOD_S` | 10 | Wake-schedule period. |
| `DUTY_CYCLE` | 0.3 | Awake fraction for an idle node at full battery. |

## 3. Node state

```
battery         float 0..1
is_gateway      bool
role            NORMAL | LOW_BATTERY      (LOW_BATTERY iff battery < BATTERY_RELAY_MIN and not gateway)
gw_score        float 0..1                (always 1.0 for a gateway)
gw_score_t      time of last aging
store           bundles, max BUFFER_CAPACITY
delivered       set of msg_ids known delivered (anti-packets), max ACK_CACHE
```

Bundle fields (wire and storage):

```
msg_id          string (UUID on phones, integer in simulation)
priority        P0 | P1 | P2
origin_device   string
origin_ts       creation timestamp (string on the wire, as in v1)
created_at      seconds, used for LIFETIME_S
lat, lng, type, severity, text      payload (unchanged from v1)
hop_count       int, incremented by the receiver
ttl             int, = TTL_HOPS[priority] at creation
copies          int, remaining copy budget held by this node (NOT part of payload_hash)
```

`payload_hash` is unchanged from v1 (`msg_id|lat|lng|type|origin_ts`, see `routes/sos_mesh.py`), so the
backend needs no change. `hop_count`, `ttl` and `copies` may change in transit.

## 4. Rules

### 4.1 Gateway score (PRoPHET-style, destination class "any gateway")

Before any use, age the score: `g = g * GW_GAMMA ^ ((now - gw_score_t) / GW_AGING_UNIT_S)`; set `gw_score_t = now`.
On every contact of node A with node B (after both aged):
- If B is a gateway: `g_A = g_A + (1 - g_A) * GW_P_INIT`.
- Else (transitivity): `g_A = max(g_A, g_A + (1 - g_A) * g_B * GW_BETA)`.
Use the scores exchanged at contact start (both sides update from the other's pre-contact value).

### 4.2 Contact sequence (both directions)

1. Exchange `Hello` (section 5): battery, is_gateway, role, gw_score, offer summary, recent delivered ids.
2. **ACK merge**: each side adds the other's delivered ids to `delivered` and deletes those bundles from its store.
3. Update gateway scores (4.1).
4. Each side runs the sender rules (4.3 to 4.7) and transfers the selected bundles, highest priority
   first, then oldest `created_at` first, until the contact ends.
5. When a gateway receives a bundle it uploads it; on success it adds the id to `delivered`.

### 4.3 Who may receive what

- Peer is a gateway: send every bundle in the store that the gateway lacks, regardless of TTL, copies,
  probability, burst rule or role. Delivery happens here.
- Sender is `LOW_BATTERY`: send only bundles it originated, and only to gateways or to `NORMAL` peers.
- Peer is `LOW_BATTERY` (and not a gateway): send it nothing (it must not spend energy relaying).
- Never send a bundle whose id is in the peer's offer summary, or in `delivered`, or that has expired
  (`now - created_at >= LIFETIME_S`), or with `hop_count >= ttl`.
- P2 only if the contact has lasted at least `BURST_CONTACT_S`.

### 4.4 Copy budget (spray and focus)

Each bundle is created with `copies = COPY_BUDGET[priority]` at the origin.
- **Spray phase** (`copies > 1`): give the peer `floor(copies / 2)`, keep `ceil(copies / 2)`.
- **Focus phase** (`copies == 1`): hand the copy over only if `g_peer >= g_self + FOCUS_DELTA`. The sender
  then deletes its copy (custody moves). Otherwise keep it and wait.
- A gateway peer always receives (4.3); the sender keeps its copies until the ACK arrives.

### 4.5 Forwarding probability (spray phase only)

```
p = BASE_FORWARD_P[priority]
p *= min(1, DENSITY_KNEE / max(1, neighbour_count))     # adaptive flooding
p *= 0.3 + 0.7 * peer_battery                           # battery-aware relaying
```
P0 is exempt from the density factor (P0 always gets `min(1, ...) = 1`). Draw once per bundle per contact.

### 4.6 Priority-aware buffer

When a bundle arrives and the store is full:
- Find the lowest-priority class present (P2, then P1, then P0) and, within it, the oldest `created_at`.
- If that bundle's priority is the same as or lower than the incoming bundle's, evict it and store the
  incoming one. Otherwise reject the incoming bundle.
So P0 is never evicted to make room for P1/P2. Bundles past `LIFETIME_S` are purged before this check.

### 4.7 Wake schedule

Per period of `DUTY_PERIOD_S` seconds, a node is awake `DUTY_PERIOD_S` seconds if it carries a P0 or is
a gateway; otherwise `max(1, floor(DUTY_PERIOD_S * DUTY_CYCLE * (0.5 + 0.5 * battery)))` seconds. Two
nodes can exchange only while both are awake.

## 5. Hello / wire format (phones)

BLE service UUID `7e57a000-5e50-4d65-8a00-000000000001`.

**Advertisement service data** (8 bytes): `[version=2, flags, battery_pct, gw_score*255, bundle_count (cap 255), node_tag (3 bytes)]`.
`flags` bit 0 = gateway, bit 1 = LOW_BATTERY, bit 2 = carrying P0.

**GATT characteristics** (all under the service above):

| UUID suffix | Name | Op | Content |
|---|---|---|---|
| `...0002` | HELLO | read | UTF-8 JSON `{"v":2,"node":..,"battery":..,"gateway":..,"role":..,"gw_score":..,"offer":{"bits":..,"hashes":..,"b64":..},"delivered":[up to 64 recent ids],"protocol":"resqnet|epidemic|spray_wait"}` |
| `...0003` | BUNDLE | write (with response) | UTF-8 JSON of one bundle including `copies` given to the receiver. Larger than the negotiated MTU minus 3: split into chunks with a 4-byte header `[seq_hi, seq_lo, total_hi, total_lo]` and reassemble. |
| `...0004` | ACKS | read | UTF-8 JSON list of up to 256 most recent delivered ids. |

Client side (the phone that connected): read HELLO, read ACKS, then write the bundles it selected. The
server side does the same in reverse by acting as client on its own next connection (or both sides open a
connection; duplicate transfers are harmless because of msg_id de-duplication).

## 6. Protocol variants (for comparisons and field trials)

All variants share the store, ACK merge (4.2 step 2), lifetime expiry, wake schedule and radio/energy
model, so differences come from forwarding only.

| Name | Forwarding rule |
|---|---|
| `epidemic` | Send every bundle the peer lacks (TTL still applies). |
| `flood_hop` | `epidemic` with `ttl = 5` for all priorities (what the original BLE app on branch `sos` did). |
| `spray_wait` | Binary spray with `L = 8` for all priorities, then direct delivery to a gateway only. |
| `prophet` | PRoPHET with the gateway score of 4.1 as delivery predictability; forward if `g_peer > g_self`. Single copy per hand-off is NOT required (standard PRoPHET replicates). |
| `maxprop` | MaxProp-style: replicate to peer, order transmissions by hop count then estimated delivery cost (1 - gateway score); drop highest-cost first when full. |
| `direct` | Hand bundles only to a gateway. |
| `gossip_v1` | v1 rules (docs/SOS_MESH.md), for reproducing earlier numbers. |
| `resqnet` | This spec (v2). |

### 6.1 Ablation switches (each defaults to on for `resqnet`)

| Switch | Off means |
|---|---|
| `priorities` | All bundles use P0's TTL, lifetime, copy budget and base probability. |
| `copy_budget` | Unlimited copies (no spray/focus; probability rule only). |
| `gateway_score` | Focus phase hands over only to gateways (plain spray-and-wait wait phase); score not tracked. |
| `priority_buffer` | Full store evicts the oldest bundle regardless of priority. |
| `battery_roles` | No LOW_BATTERY role. |
| `adaptive_density` | Density factor fixed at 1. |
| `duty_cycle` | Always awake. |
| `acks` | No ACK merge (bundles live until lifetime). Applies to every protocol, default on everywhere. |

## 7. Metrics (identical definitions in both simulators and the field-log analyser)

- **Delivery ratio** per priority = delivered bundles / created bundles of that priority.
- **Latency** = delivery time - created_at, for delivered bundles (report median and p90).
- **Hop count** of the first delivered copy.
- **Transmissions per delivered bundle** = all bundle transmissions (any priority) / delivered bundles; also per P0.
- **Energy**: per transmission `TX_COST = 1.0`, per reception `RX_COST = 0.4`, per awake second `0.02`,
  per sleeping second `0.002` (units). Report mean energy per node and per delivered bundle.
- **Battery and lifetime**: each node starts with `battery ~ U(0.2, 1.0)` (simulation) and capacity
  `BATTERY_CAPACITY = 400` energy units; battery falls by energy/capacity. A node at 0 is dead (no radio).
  Network lifetime = time until 10% (and 50%) of nodes are dead.
- **Buffer**: mean occupancy, and drops by cause (`evicted`, `expired`, `rejected_full`).

## 8. Kotlin API (mesh-core, v2)

Package `net.resqnet.mesh`. Existing public types (`Bundle`, `Priority`, `BundleStore`, `OfferHash`,
`AckTier`, `ServerAck`, `AckManager`, `GatewaySync`) stay source-compatible; new fields get defaults.

```kotlin
enum class Protocol { RESQNET, EPIDEMIC, SPRAY_WAIT, FLOOD_HOP }   // what the app can run in field trials

data class ProtocolConfig(                      // section 2 constants + section 6.1 switches
    val protocol: Protocol = Protocol.RESQNET,
    val copyBudget: Map<Priority, Int> = mapOf(P0 to 32, P1 to 8, P2 to 4),
    val lifetimeSeconds: Map<Priority, Long> = mapOf(P0 to 21600, P1 to 10800, P2 to 3600),
    val bufferCapacity: Int = 200,
    val batteryRelayMin: Double = 0.20,
    val focusDelta: Double = 0.10,
    val gwPInit: Double = 0.75, val gwBeta: Double = 0.25, val gwGamma: Double = 0.98, val gwAgingUnitSeconds: Long = 30,
    val densityKnee: Int = 3, val burstContactSeconds: Int = 30,
    val priorities: Boolean = true, val copyBudgetOn: Boolean = true, val gatewayScoreOn: Boolean = true,
    val priorityBuffer: Boolean = true, val batteryRoles: Boolean = true, val adaptiveDensity: Boolean = true,
    val dutyCycleOn: Boolean = true, val acks: Boolean = true,
)

class GatewayScore(cfg: ProtocolConfig, isGateway: () -> Boolean) {
    fun value(nowSeconds: Long): Double                  // aged value
    fun onContact(peerIsGateway: Boolean, peerScore: Double, nowSeconds: Long)
}

data class Hello(val nodeId: String, val battery: Double, val isGateway: Boolean, val lowBattery: Boolean,
                 val gwScore: Double, val offer: OfferHash, val recentDelivered: List<String>, val protocol: Protocol)

data class Transfer(val bundle: Bundle, val copiesGiven: Int, val dropLocalAfter: Boolean)

class ForwardingEngine(cfg: ProtocolConfig, random: Random = Random.Default) {
    /** Sender rules 4.3-4.5 for one contact: what to send to this peer, in order. */
    fun plan(self: Hello, peer: Hello, store: BundleStore, neighbourCount: Int, contactSeconds: Int, nowSeconds: Long): List<Transfer>
    /** Apply a completed transfer on the sender side (copies kept, custody drop). */
    fun onSent(store: BundleStore, t: Transfer)
    /** Receiver side: hop+1, copies = copiesGiven, priority-aware buffer (4.6). Returns false if rejected/duplicate. */
    fun onReceived(store: BundleStore, incoming: Bundle, copiesGiven: Int, nowSeconds: Long): Boolean
}

class PriorityBuffer(cfg: ProtocolConfig) {           // 4.6, used by stores
    fun admit(current: List<Bundle>, incoming: Bundle, nowSeconds: Long): Admission   // Admission(accept, evictIds, dropReason)
}
```

`GossipEngine` (v1) stays for `gossip_v1` comparisons and existing tests.

## 9. Field-trial log (phones, CSV)

One row per event, columns:
`ts_ms, node, event, peer, msg_id, priority, bytes, rssi, battery, protocol, detail`
with `event` in `created, contact_start, contact_end, hello, sent, received, rejected, evicted, expired,
uploaded, server_ack, ack_merged, battery`. `scripts/analyze_field_logs.py` (sim/mesh) turns a folder of
these files into the section 7 metrics plus contact-duration, inter-contact-time, RSSI and throughput
distributions that the simulators can use as parameters.

## 10. Resolved details (normative; added after the first implementation)

These settle points sections 4-6 left open. All implementations follow them.

1. **Gateway rule first.** "Peer is a gateway" overrides every other rule. Even a LOW_BATTERY sender hands every bundle, not only its own, to a gateway. The same gateway rule applies to every protocol.
2. **Focus comparison.** The hand-off test compares the peer's pre-contact gateway score with the sender's score after this contact's update (4.1), with tolerance 1e-9.
3. **`priorities = false`** changes only TTL, lifetime, copy budget and base probability. The P0 density exemption, the P2 burst rule, transfer order and eviction order still use the real priority.
4. **Switch scope.** Only `acks` and `duty_cycle` apply to every protocol. The other switches affect `resqnet` only. Baseline variants use a plain drop-oldest buffer, with no battery roles, burst rule, density factor or probability. `maxprop` keeps its own drop policy.
5. **Hop TTL** applies to relay transfers in every variant. A gateway still receives regardless. `flood_hop` uses ttl 5.
6. **A gateway's score** is 1.0. It ages down from 1.0 once the node stops being a gateway.
7. **Copies on receipt** = `max(1, copies_given)`.
8. **Re-planning within one contact** is allowed, for example when P2 becomes eligible at 30 s. A bundle already decided in that contact (sent, or its probability drawn) is not resent or redrawn.
9. **Wire details (phones).**
   - A payload that fits in one write is sent without the chunk header; its first byte is `{` or `[`. Larger payloads carry the 4-byte header, with `seq` counted from 0. Each write carries at most `min(MTU - 3, 512)` bytes.
   - HELLO and ACKS reads are capped at 512 bytes, so implementations trim the delivered list and offer to fit.
   - Bundle JSON uses `origin_device` (decoders also accept `origin_device_id`). `created_at` is seconds, with millisecond decimals. `role` is `NORMAL` or `LOW_BATTERY`.
   - The advertisement `node_tag` is the first 3 bytes of SHA-256(node id).
