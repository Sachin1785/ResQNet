# SOS Mesh protocol

Offline SOS over Bluetooth LE between phones, delivered to dispatch by any phone that has internet
(a "gateway"). Code: `sos-mesh-app/mesh-core` (protocol, tested), `sos-mesh-app/app` (Android shell),
`backend/routes/sos_mesh.py` (server), `sim/mesh` (simulator).

## Bundle

| Field | Notes |
|---|---|
| `msg_id` | UUID from the origin phone; global idempotency key |
| `priority` | `P0` SOS/casualty, `P1` status, `P2` bulk. P0 creates/merges an incident; P1/P2 are stored |
| `origin_ts`, `lat`, `lng`, `type`, `severity?`, `text?`, `origin_device_id` | report content |
| `hop_count`, `ttl` | incremented / checked by relays (TTL hops: P0 12, P1 6, P2 3) |
| `payload_hash` | `sha256("{msg_id}|{lat:.6f}|{lng:.6f}|{type}|{origin_ts}")`; relays cannot alter content |

## Forwarding (GossipEngine)

`p = base(priority) * min(1, 3 / neighbours) * (0.3 + 0.7 * peer_battery)`; base P0 1.0, P1 0.6,
P2 0.3. Gateways receive everything. P2 waits for a contact of at least 30 s (WiFi Direct burst).
Radios duty-cycle 30% of each 10 s (scaled by battery) but stay on while carrying a P0.

Peers first exchange an **OfferHash** (Bloom filter of held ids, ~1% false positives) and send only
what the other side lacks, highest priority first.

## Acknowledgements (MultiTierAck)

`LOCAL_RELAY` (a neighbour stored it) < `RECEIPT` (return receipt from further away) < `GATEWAY`
(server ACK). A `GATEWAY` ack floods back through the mesh and removes the bundle from every store
that learns it; the origin phone shows "Delivered to dispatch".

## Gateway upload

`POST /api/mesh/sync` with `X-Device-Id`, `X-Timestamp`, `X-Signature = hex(HMAC_SHA256(secret,
"<ts>." + body))`, timestamps within 300 s. Response: one ACK per bundle, `stored | merged |
duplicate | rejected` (with a reason). Contract: [openapi/mesh.yaml](openapi/mesh.yaml). The Kotlin
client and the Python server are checked against shared test vectors (signature and payload hash).

## Simulation (sim/mesh, 120 phones, 2 km x 2 km, 4 gateways, 1 h, 5 seeds)

| Protocol | P0 delivery | P0 median latency | Tx per delivered P0 | Energy / node |
|---|---|---|---|---|
| epidemic | 1.00 | 590 s | 113 | 153 |
| spray-and-wait (8 copies) | 0.97 | 739 s | 9 | 78 |
| ResQNet gossip | **1.00** | **596 s** | 26 | **69** |

Full table: `sim/mesh/results/RESULTS.md`. Unit-disc radio, no interference, synthetic mobility:
use it to tune parameters, then validate in a hallway test with 4+ phones from 2+ manufacturers.

## Not done yet (device sprint)

GATT transfer (`BleGattRelay.exchange` is an outline), WiFi Direct burst handoff, battery
measurement over a 2-hour run, and on-device field tests. The Android module is not compiled in CI
because it needs the Android SDK.
