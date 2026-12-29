# SOS Mesh protocol

Offline SOS over Bluetooth LE between phones, delivered to dispatch by any phone that has internet
(a "gateway"). Code: `sos-mesh-app/mesh-core` (protocol library), `sos-mesh-app/app` (Android app),
`backend/routes/sos_mesh.py` (server), `sim/mesh` (Python simulator), `sos-mesh-research/one` (ONE
simulator router).

**The current protocol is v2. Its normative definition is
[SOS_MESH_PROTOCOL_V2.md](SOS_MESH_PROTOCOL_V2.md)** (rules, constants, variants, ablation switches,
metrics, field-log format). This page is a short overview; where they differ, the spec wins.

## Bundle

| Field | Notes |
|---|---|
| `msg_id` | UUID from the origin phone; global idempotency key |
| `priority` | `P0` SOS/casualty, `P1` status, `P2` bulk. P0 creates/merges an incident; P1/P2 are stored |
| `origin_ts`, `lat`, `lng`, `type`, `severity?`, `text?`, `origin_device_id` | report content |
| `hop_count`, `ttl` | incremented / checked by relays (TTL hops: P0 12, P1 6, P2 3) |
| `copies` | v2: remaining copy budget held by this node (P0 32, P1 8, P2 4 at creation); not hashed |
| `payload_hash` | `sha256("{msg_id}|{lat:.6f}|{lng:.6f}|{type}|{origin_ts}")`; relays cannot alter content |

## v2 in one paragraph

On every contact the phones exchange a Hello (battery, gateway flag, role, gateway score, offer
summary, recent delivered ids), merge delivery ACKs (and delete delivered bundles), and update a
PRoPHET-style **gateway score** (how likely this phone is to meet a gateway soon). A gateway peer gets
every bundle it lacks. Otherwise each bundle has a **copy budget**: while it has more than one copy it is
**sprayed** (half the copies to the peer) with a probability that depends on priority, local density
(P0 exempt) and the peer's battery; with one copy left it is handed over only to a peer with a clearly
higher gateway score (**focus**, custody moves). P0 is sent first, a full store never evicts P0 for P1/P2,
phones below 20% battery stop relaying (**LOW_BATTERY** role), P2 waits for a long contact, and radios
duty-cycle except while carrying a P0. Each mechanism can be switched off for ablations (spec 6.1).

## v1 (history; protocol `gossip_v1` in the simulator)

`p = base(priority) * min(1, 3 / neighbours) * (0.3 + 0.7 * peer_battery)`; base P0 1.0, P1 0.6,
P2 0.3. Gateways receive everything. P2 waits for a contact of at least 30 s. Radios duty-cycle 30% of
each 10 s (scaled by battery) but stay on while carrying a P0. Peers first exchange an **OfferHash**
(Bloom filter of held ids, ~1% false positives) and send only what the other side lacks, highest
priority first.

## Acknowledgements (MultiTierAck)

`LOCAL_RELAY` (a neighbour stored it) < `RECEIPT` (return receipt from further away) < `GATEWAY`
(server ACK). A `GATEWAY` ack spreads back through the mesh and removes the bundle from every store
that learns it; the origin phone shows "Delivered to dispatch".

## Gateway upload

`POST /api/mesh/sync` with `X-Device-Id`, `X-Timestamp`, `X-Signature = hex(HMAC_SHA256(secret,
"<ts>." + body))`, timestamps within 300 s. Response: one ACK per bundle, `stored | merged |
duplicate | rejected` (with a reason). Contract: [openapi/mesh.yaml](openapi/mesh.yaml). The Kotlin
client and the Python server are checked against shared test vectors (signature and payload hash).

## Simulation

`sim/mesh` simulates v2 against epidemic, flood (TTL 5), spray-and-wait, PRoPHET, MaxProp, direct
delivery and v1 gossip, with the same store, ACK, lifetime, wake-schedule, radio-capacity and energy
model for every protocol, battery depletion and node death, random-waypoint or Mumbai street-map
mobility, and sweeps, ablations, congestion, lifetime and a ONE cross-check scenario. How to run it and
what every experiment does: [sim/mesh/README.md](../sim/mesh/README.md).

Results: pending (see GUIDE.md).

The earlier table on this page (v1, 5 seeds) came from a simulator in which every protocol's forwarding
check could read the global set of delivered bundles and only the gossip protocol spread delivery ACKs
and duty-cycled, which favoured gossip. Those numbers are not used any more; they can still be
regenerated exactly with `python -m sim.mesh.run_experiments --legacy`, and the `legacy_oracle`
experiment measures how much the bias mattered.
