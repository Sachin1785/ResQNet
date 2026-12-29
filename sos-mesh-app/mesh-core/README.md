# mesh-core

Pure Kotlin/JVM library (no Android dependencies, no third-party dependencies) with all SOS mesh
protocol logic. The Android app (`sos-mesh-app/app`) does radio, persistence and UI and calls this
library for every decision. The normative spec is `docs/SOS_MESH_PROTOCOL_V2.md`; this README
describes how the library implements it.

Build and test (JDK 17 to 21; no Android SDK needed):

```
cd sos-mesh-app
./gradlew :mesh-core:test          # Windows: gradlew.bat :mesh-core:test
```

Reports: `sos-mesh-app/mesh-core/build/reports/tests/test/index.html`.

## Spec section to class

| Spec | Class / function |
|---|---|
| 2 constants, 6.1 ablation switches | `ProtocolConfig` (+ `Priority` enum defaults) |
| 3 node state | `BundleStore` (store + delivered set), `GatewayScore`, `Hello` |
| 3 bundle fields | `Bundle` (`copies` new; `createdAtMs` = `created_at` * 1000) |
| 4.1 gateway score | `GatewayScore` |
| 4.2 contact sequence | `ForwardingEngine.hello / mergeAcks / plan / onSent / onReceived` |
| 4.3 who receives what, 4.4 spray and focus, 4.5 probability | `ForwardingEngine.plan`, `forwardProbability`, `onSent` |
| 4.6 priority buffer | `PriorityBuffer`, `Admission`, `DropReason`, `BundleStore.admit` |
| 4.7 wake schedule | `WakeSchedule` (top-level `awakeSeconds` kept) |
| 5 wire format | `Wire` (Hello / Bundle / ACKS JSON, UUIDs, `chunk`), `Reassembler`, `Advertisement` |
| 6 variants | `Protocol` (`RESQNET`, `EPIDEMIC`, `SPRAY_WAIT`, `FLOOD_HOP`) |
| 7 metric names (drop causes) | `DropReason.csv` |
| 9 field log | `FieldEvent`, `FieldLogEvent`, `FieldLog`, `FieldLogSink`, `CsvFieldLogSink`, `MemoryFieldLogSink` |
| v1 (`gossip_v1`) | `GossipEngine`, `LinkContext` (unchanged) |
| Gateway upload | `GatewaySync`, `AckManager`, `ServerAck` (unchanged; backend contract unchanged) |

## API overview

```kotlin
val cfg = ProtocolConfig(protocol = Protocol.RESQNET)        // or EPIDEMIC / SPRAY_WAIT / FLOOD_HOP, switches
val engine = ForwardingEngine(cfg, Random.Default)            // Random only through this
val score = GatewayScore(cfg, isGateway = { hasValidatedInternet() }, initialValue = saved, initialTimeSeconds = savedT)
val store: BundleStore = RoomBundleStore(...)                 // app; tests use InMemoryBundleStore(cfg.ackCache)
```

`BundleStore` has six abstract methods (unchanged from v1) plus defaults: `count`, `update`,
`isDelivered`, `markDelivered`, `recentDelivered(limit)`, `admit(bundle, buffer, now)`,
`purgeExpired(predicate)`. A Room store **must override `recentDelivered`** (the default returns an
empty list, so the node would never send anti-packets) and should override `admit` to run in a
transaction. Every method's contract is in the KDoc of `BundleStore.kt`.

## Driving a contact (what the app does)

Times are seconds (`nowSeconds = System.currentTimeMillis() / 1000`).

Creating an SOS on this phone:
```kotlin
val b = Bundle(msgId = uuid, priority = Priority.P0, originTs = isoNow, lat = .., lng = .., type = "medical",
               originDeviceId = nodeId, createdAtMs = System.currentTimeMillis())
val a = engine.originate(store, b, now)      // sets hop 0, ttl, copies; goes through the 4.6 buffer
log(FieldEvent.CREATED ...); a.evictIds / a.expiredIds -> log EVICTED / EXPIRED
```
`nodeId` must be the same string in `Hello.nodeId` and in `Bundle.originDeviceId` of the bundles
this phone creates (the LOW_BATTERY rule compares them).

Advertising: `Advertisement.of(hello, store.count(), engine.carryingP0(store)).encode()` as service
data under `Wire.SERVICE_UUID`. Scanning: `Advertisement.decode(serviceData)`. Radio on/off:
`WakeSchedule.isAwake(cfg, battery, engine.carryingP0(store), isGateway, now)`.

One contact, on each phone (each side acts as GATT client towards the other, section 5):
```kotlin
engine.purgeExpired(store, now)                                    // log EXPIRED for each id
val mine = engine.hello(nodeId, battery, isGateway, score.value(now), store)
// GATT server serves:  HELLO = Wire.encodeHelloFitting(mine)   ACKS = Wire.encodeAcksFitting(engine.acksPayload(store))
// GATT client reads:
val peer = Wire.decodeHello(readHello())
val peerAcks = Wire.decodeAcks(readAcks())
engine.mergeAcks(store, peer); engine.mergeAcks(store, peerAcks)   // 4.2 step 2, log ACK_MERGED
score.onContact(peer.isGateway, peer.gwScore, now)                 // 4.2 step 3 (peer's pre-contact score)
val plan = engine.plan(mine.copy(gwScore = score.value(now)), peer, store,
                       neighbourCount = recentlySeenPeers, contactSeconds = secondsSinceContactStart, nowSeconds = now)
for (t in plan) {                                                  // already in priority / age order
    val ok = writeAll(Wire.chunk(Wire.encodeTransfer(t), mtu))     // BUNDLE characteristic, write with response
    if (!ok) break                                                 // contact ended
    engine.onSent(store, t)                                        // keeps ceil(copies/2) or drops (custody)
    log(FieldEvent.SENT, msgId, bytes, "copies=${t.copiesGiven}")
}
```
GATT server, BUNDLE write handler (one `Reassembler` per remote device):
```kotlin
val msg = reassembler.accept(value) ?: return                       // null until the last chunk
val b = Wire.decodeBundle(msg)
val a = engine.receive(store, b, b.copies, now)                     // hop+1, copies, 4.6 buffer
// a.accept -> RECEIVED, else REJECTED with a.dropReason.csv; a.evictIds -> EVICTED; a.expiredIds -> EXPIRED
// if this phone is a gateway: GatewaySync.sync(...) then AckManager(store).onServerAcks(acks)  -> UPLOADED / SERVER_ACK
```
P2 bundles appear in `plan` only once `contactSeconds >= 30`, so the app should re-plan during a long
contact (e.g. every 10 s while connected). Keep one `val decided = HashSet<String>()` per contact and
pass it to every `plan(..., decided)` call of that contact: bundles already planned or that failed
their probability draw are skipped, so each bundle is sent and drawn at most once per contact (4.5).

Persist `score.storedValue` / `score.storedTimeSeconds` across app restarts.

## Behaviour notes and interpretations

These are places where the spec leaves room; the library chooses as follows.

1. **Gateway peer first.** 4.3 lists "peer is a gateway: send everything regardless of ... role" and
   "LOW_BATTERY sender: only own bundles, only to gateways or NORMAL peers". The library applies the
   gateway rule first, so a LOW_BATTERY sender hands *all* its bundles to a gateway (delivery is the
   cheapest use of its energy). The gateway rule (everything the gateway lacks, except lifetime-expired,
   in its offer, or delivered) is used by every protocol variant. The sender keeps its copies
   (`copiesGiven = 1`, `copiesKept = copies`).
2. **Scores in the focus test.** `plan` compares `peer.gwScore` (from the peer's Hello, i.e. its
   pre-contact value) with `self.gwScore` as passed in; the recommended call passes this node's score
   after the 4.1 update of this contact, because 4.2 runs step 3 before step 4. A tolerance of `1e-9`
   is used in `g_peer >= g_self + FOCUS_DELTA`.
3. **`priorities = false`** changes exactly TTL, lifetime, copy budget and base probability to P0's.
   P0's density exemption, the P2 burst rule, transfer order and buffer eviction order still use the
   real class.
4. **Switch scope.** `acks` and `dutyCycleOn` apply to every protocol. All other switches only affect
   `RESQNET`. The variants never use LOW_BATTERY roles, the burst rule, the density factor, probability
   draws or the priority buffer (they evict the oldest bundle when full), and keep per-priority lifetimes.
5. **SPRAY_WAIT / EPIDEMIC TTL.** Hop TTL (`hop_count >= ttl` not relayed) is applied to relay
   transfers in every variant (section 2 states it generally). `FLOOD_HOP` uses `ttl = 5` both at
   origin and when deciding (whatever `ttl` a received bundle carries).
6. **Gateway score while a gateway.** The stored score is set to 1.0 while the phone is a gateway, so
   after losing internet it ages down from 1.0. With `gatewayScoreOn = false`, `value()` is 1.0 for a
   gateway and 0.0 otherwise.
7. **Lifetime** is checked with millisecond precision: expired iff `now*1000 - createdAtMs >= LIFETIME_S*1000`.
8. **Copies on receipt** are `max(1, copiesGiven)`. EPIDEMIC and FLOOD_HOP bundles carry `copies = 1`
   (unused).
9. **Delivered ids** in the in-memory store are an LRU of `ACK_CACHE` ids: re-marking an id refreshes it.
   `mergeAcks` only marks ids that are not already delivered, so merging does not refresh.

## Deviations from SOS_MESH_PROTOCOL_V2

- **API additions** (all with defaults, so code written against section 8 compiles):
  `ProtocolConfig` has extra parameters after `acks` (`ttlHops`, `baseForwardP`, `ackCache`,
  `dutyPeriodSeconds`, `dutyCycle`, `sprayWaitCopies`, `floodHopTtl`, `helloDeliveredMax`,
  `acksCharacteristicMax`); `Transfer` has `copiesKept` and `toGateway`; `plan` has an optional `decided` set for re-planning within one contact; `Admission` has `expiredIds`
  (bundles purged as expired, reason `expired`, separate from `evictIds`); `GatewayScore` takes optional
  `initialValue` / `initialTimeSeconds`. `PriorityBuffer.admit` also refuses an incoming bundle that is
  itself expired (`DropReason.EXPIRED`) or a duplicate.
- **GATT write size.** `Wire.chunk` uses `min(MTU - 3, 512)` bytes per write, because the Bluetooth
  Core spec caps an attribute value at 512 bytes and Android rejects longer writes even at MTU 517. A
  message that fits in one write is sent without the 4-byte header; the `Reassembler` recognises it by
  its first byte (`{` or `[`, which a chunk header can never start with below 4096 chunks). `seq` counts
  from 0.
- **HELLO / ACKS reads are capped at 512 bytes** for the same reason. A Hello with 64 UUID delivered ids
  plus an offer for 200 bundles is about 3 KB, so `Wire.encodeHelloFitting` drops the oldest delivered
  ids until the Hello fits, and `Wire.encodeAcksFitting` keeps only the most recent ids that fit. The
  full delivered set still spreads over successive contacts. (Alternative for the app: serve the
  characteristic with offset reads; Android's client stack still stops at 512 bytes.)
- **Wire field names.** The bundle JSON uses `origin_device` (spec section 3); the decoder also accepts
  `origin_device_id` (backend name). `created_at` is seconds with millisecond decimals. `role` is
  `"NORMAL"` or `"LOW_BATTERY"` (decoded case-insensitively). Upload to the backend still goes through
  `GatewaySync.toJson` with the backend's field names; `copies` and `created_at` are not uploaded.
- **Advertisement `node_tag`** is the first 3 bytes of SHA-256(nodeId) (the spec does not define it).
