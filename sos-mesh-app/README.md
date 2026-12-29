# ResQNet SOS Mesh (Android)

Phones relay SOS messages to each other over Bluetooth Low Energy (BLE) with no internet. Any phone
that has internet becomes a **gateway** and uploads them to the ResQNet backend (`POST /api/mesh/sync`).
The protocol is specified in [`docs/SOS_MESH_PROTOCOL_V2.md`](../docs/SOS_MESH_PROTOCOL_V2.md).

| Module | What it is | Needs |
|---|---|---|
| `mesh-core/` | Pure Kotlin protocol library: forwarding rules, gateway score, priority buffer, wire format, field-log format. Every protocol decision is made here. | JDK 17 to 21 |
| `app/` | Android app (`net.resqnet.sos`): BLE radio, GATT server/client, Room storage, gateway upload, foreground service, Compose UI, field-trial logging. Calls `mesh-core` for every decision. | Android SDK 35, JDK 17 or 21 |

The earlier proof-of-concept app (`android-gatt/`, epidemic gossip with a hop limit) was replaced by
`app/`; its code is in git history (it is what the `flood_hop` protocol option reproduces).

## Architecture (app)

```
ui/ (Compose, Material 3)        MainActivity -> MeshApp: SOS (Home), Messages, Peers, Settings
  MainViewModel  ------------->  MeshGraph (App.kt): one instance per process, shared with the service and WorkManager
service/MeshService  (foreground: connectedDevice [+ location])
  |- ble/BleRadio            advertiser (8-byte service data) + scanner (hardware filter on version byte 2)
  |- ble/NeighbourTable      contacts per node tag: neighbour count, contact seconds, RSSI
  |- ble/PeerCooldown        one GATT contact at a time per peer, 30 s cooldown, exponential backoff on failure
  |- ble/GattServerHost      HELLO (read), BUNDLE (write with response), ACKS (read)
  |- ble/GattClientSession   connect -> MTU 517 -> discover -> read HELLO, ACKS -> write bundles (Wire.chunk)
  |- mesh/MeshNode           spec 4.2 contact sequence on top of mesh-core ForwardingEngine/GatewayScore/Wire
  |- wake loop               mesh-core WakeSchedule.isAwake (spec 4.7) switches scan + advertise on/off
  |- gateway/GatewayUploader mesh-core GatewaySync (HMAC-signed) + AckManager; retries with BackoffPolicy
data/RoomBundleStore         mesh-core BundleStore on Room: bundles + copies, ack tiers, delivered ids, admit()
gateway/GatewaySyncWorker    WorkManager: upload on offline->online (exp. backoff) + every 15 min
fieldlog/FieldLogger         spec section 9 CSV via mesh-core FieldLog; export with the share sheet
settings/                    AppSettings (protocol, ablations, field trial, API URL), CredentialStore (Keystore)
```

One contact (each phone acts as GATT client towards the other):
1. The scanner sees the peer's advertisement (`[2, flags, battery%, gw_score*255, bundle_count, node_tag(3)]`).
   At the start of the radio contact, if the advertisement has the gateway flag or a non-zero `gw_score`, the
   phone applies the spec 4.1 score update from it right away (`GatewayScore.onContact(peerIsGateway,
   adv.gwScore)`), whether or not it will ever connect. This is how a phone that carries nothing, and the GATT
   server side (which never sees the client's HELLO), still raise their score near a gateway.
2. The contact loop picks one peer (gateways first, then higher gateway score, then stronger RSSI) that is not
   cooling down and not `LOW_BATTERY` (a `LOW_BATTERY` phone without own bundles only contacts gateways), connects, asks for MTU 517 and discovers the service.
   A phone that holds nothing connects only for ACKs: one ACK-only session per radio contact, to a gateway or to
   a non-`LOW_BATTERY` peer that advertises bundles, and never when `acks` is off or the phone itself is
   `LOW_BATTERY`. Such a session reads HELLO and ACKS, merges, and writes nothing.
3. It reads HELLO and ACKS, merges the delivered ids (anti-packets), updates the gateway score with the
   peer's pre-contact score unless the advertisement already did so in this radio contact, and asks `ForwardingEngine.plan` what to send (neighbour count and contact
   duration come from the scanner; one `decided` set per radio contact so each bundle is drawn once).
   The score update runs once per radio contact, shared by the advertisement and every GATT session of that
   contact. The one exception: a peer whose advertisement turns on the gateway flag during the contact counts
   once more, as a meeting with a gateway.
4. Each `Transfer` is written to BUNDLE (`Wire.chunk`; a message that fits one write has no header,
   larger ones carry the 4-byte `[seq, total]` header). The response to the last write is 0 (stored)
   or `0x80` (refused: duplicate, delivered, buffer full). On success `ForwardingEngine.onSent` keeps
   `ceil(copies/2)` or drops the copy (custody), and the phone's own bundles reach tier `LOCAL_RELAY`.
5. The receiving phone's GATT server reassembles, decodes and runs `ForwardingEngine.receive`
   (hop + 1, copies, priority buffer). A gateway uploads it right away.

Delivery tiers shown in Messages: `LOCAL_RELAY` (a neighbour stored it), `RECEIPT` (server rejected it, or a
receipt came back), `GATEWAY` (the server acknowledged it: `stored | merged | duplicate`). A GATEWAY ack
spreads to every phone through HELLO/ACKS and removes the bundle from their stores.

### Gateway mode

A phone is a gateway while its default network has `NET_CAPABILITY_VALIDATED` **and** device credentials
are configured. It then advertises the gateway flag, reports gateway score 1.0, and uploads its store
(at most 500 bundles per request) to `<API>/mesh/sync`. Server acks are applied with `AckManager`;
rejected ids are not re-sent in a loop. Failures back off (10 s doubling to 10 min with 20% jitter; 5 min after a non-retryable HTTP error such as 401/403);
WorkManager retries offline->online transitions with exponential backoff from 30 s and runs a 15-minute
periodic upload even when the relay is stopped.

## Permissions

| Android | Requested at runtime | Why |
|---|---|---|
| 12+ (API 31+) | `BLUETOOTH_SCAN` (`neverForLocation`), `BLUETOOTH_ADVERTISE`, `BLUETOOTH_CONNECT` | relay (required) |
| 8 to 11 | `ACCESS_FINE_LOCATION` | BLE scan results need it (required); location services must be on |
| all | `ACCESS_FINE_LOCATION` / `ACCESS_COARSE_LOCATION` | SOS position (optional; without it the SOS asks for coordinates) |
| 13+ | `POST_NOTIFICATIONS` | relay notification (optional) |

Install-time: `INTERNET`, `ACCESS_NETWORK_STATE`, `FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_CONNECTED_DEVICE`,
`FOREGROUND_SERVICE_LOCATION`, `RECEIVE_BOOT_COMPLETED`, legacy `BLUETOOTH`/`BLUETOOTH_ADMIN` (API <= 30).
The service runs as foreground type `connectedDevice`, plus `location` when location permission is granted
(needed on Android 8 to 11 for background scanning; dropped automatically when Android refuses it, e.g. after boot).
If Bluetooth is off, the service keeps running and resumes when it is switched on; the UI offers a button.

## Build

Requirements: Android SDK with platform 35 and build-tools (Android Studio Ladybug or newer, or the
command-line tools), **JDK 17 or 21** for Gradle (newer JDKs are not supported by Gradle 8.11.1).

Versions: Gradle 8.11.1 (wrapper), Android Gradle Plugin 8.7.3, Kotlin 2.0.21 (with the Compose compiler
plugin 2.0.21), KSP 2.0.21-1.0.28, Compose BOM 2024.12.01 (Material 3 1.3.x), Room 2.6.1, WorkManager 2.10.0,
compileSdk/targetSdk 35, minSdk 26.

```
cd sos-mesh-app
echo "sdk.dir=/path/to/Android/Sdk" > local.properties      # or set ANDROID_HOME
./gradlew :mesh-core:test                                    # protocol library tests (no SDK needed)
./gradlew :app:testDebugUnitTest                             # app JVM unit tests
./gradlew :app:assembleDebug                                 # app/build/outputs/apk/debug/app-debug.apk
./gradlew :app:assembleDebug -PresqnetApi=http://192.168.1.20:5000/api   # default backend for this build
./gradlew :app:connectedDebugAndroidTest                     # instrumented tests on a connected phone/emulator
adb install -r app/build/outputs/apk/debug/app-debug.apk
```
(Windows: `gradlew.bat`.) `settings.gradle.kts` only includes `:app` when an Android SDK is configured,
so `mesh-core` builds anywhere.

Plain `http://` works only in debug builds (`src/debug` network security config). Release builds need
`https://`. The default API URL is `http://10.0.2.2:5000/api` (the host machine as seen from the emulator);
on real phones use the backend's LAN IP or public HTTPS URL, at build time (`-PresqnetApi=`) or in Settings.

Tests:
- `app/src/test` (JVM): emergency type mapping against backend types/severities, location validation
  (refuses (0,0)), field-log CSV format, upload backoff policy, peer cooldown, neighbour table, credential
  parsing, API URL rules, protocol/ablation mapping, UI labels, BUNDLE write framing (final-chunk detection).
- `app/src/androidTest`: Room store against mesh-core's `BundleStore` contract (duplicates, delivered set,
  ACK_CACHE trimming, priority eviction, lifetime expiry, `originate`/`receive`), the contact sequence
  between two nodes through a loopback link (spray halves copies, ACK spreading, gateway delivery,
  LOW_BATTERY peers, no re-send within a contact), and the foreground service starting and stopping.

## Register a phone with the backend and configure the app

1. A dispatcher (staff account) registers the phone; the secret is returned **once**:
   ```
   curl -X POST https://<host>/api/mesh/devices -H "Authorization: Bearer <staff token>" \
        -H "Content-Type: application/json" -d '{"device_id": "phone-07", "name": "Field phone 7"}'
   # -> {"success": true, "device_id": "phone-07", "secret": "<secret>"}
   ```
2. On the phone: Settings > Gateway credentials. Paste the JSON response (or a
   `resqnet://device?id=phone-07&secret=<secret>` link, e.g. scanned from a QR code with any scanner app,
   or `phone-07:<secret>`), or type the id and secret. They are stored in EncryptedSharedPreferences
   (AES-256-GCM, key in the Android Keystore) and never logged or exported.
3. Settings > Backend API: set the API base URL (the app appends `/mesh/sync`).
4. Requests are signed as the backend expects (`backend/auth/devices.py`): `X-Device-Id`, `X-Timestamp`
   (unix seconds), `X-Signature = hex(HMAC_SHA256(secret, "<timestamp>." + body))`. The phone clock must be
   within the backend's allowed skew, or uploads fail with HTTP 401.

Only phones that should upload need credentials. Phones without credentials relay over BLE but never act
as gateways, even when online.

## Field trials (outline; the step-by-step procedure is in GUIDE.md)

1. Install the same build on 2 to 10 phones (several manufacturers if possible); grant permissions;
   disable battery optimisation for the app on aggressive OEMs.
2. On every phone: Settings > Forwarding protocol (`resqnet`, `epidemic`, `spray_wait` or `flood_hop`, the
   same on all phones), ablation switches as the run requires, Field-trial mode ON, session label like
   `t03-resqnet-6ph`. Settings > Reset between trials > Clear mesh data before each run.
3. Register one or two phones as gateways (credentials) and keep them offline until the scenario says so,
   or place them at the edge of the area with internet.
4. Generate traffic: real SOS button presses, or Settings > Field-trial mode > test traffic (P0/P1/P2).
   Use a test backend: P0 test bundles become incidents.
5. Move through the scenario (static grid, walking lines, a gateway walking in). Keep the app open or the
   notification visible.
6. Export logs (share sheet) from every phone; analyse with `python -m sim.mesh.analyze_field_logs <folder>`
   (`sim/mesh/analyze_field_logs.py`).

Field log: `files/fieldlogs/<session>_<nodeTag>.csv`, columns
`ts_ms,node,event,peer,msg_id,priority,bytes,rssi,battery,protocol,detail` (mesh-core `FieldLog`). Events:
`created, contact_start, contact_end` (radio contact from the scanner, `contact_s` in detail), `hello` (one per
GATT session; a failed session is a `hello` row with an empty `bytes` column and `error=...` in detail),
`sent` (detail: `result=stored|refused`, `copies`, `kept`, `custody`, `to_gateway`, `ms`, `kbps`, `mtu`),
`received`, `rejected` (detail `reason=<drop reason>`), `evicted`, `expired`, `uploaded`, `server_ack` (status),
`ack_merged` (`dropped`, `offered`), `battery` (every 60 s, with `awake`, `neighbours`, `carried`, and
`session=<label>` unless the label is the default `trial`).
`peer` is the peer's node id once a HELLO from it was read in this service run, otherwise `tag:<node_tag>`.
`contact_end` repeats the label its `contact_start` used, and adds `node=<id>` to detail if a HELLO named the
peer in the meantime. `contact_start` detail also carries `peer_gw_score` and `score_updated` (the advertisement
score update above). Rows of bundles received on the GATT server name the connecting device. Android
usually connects from a different random address than it advertises with, so these rows say `addr:<mac>`
unless that address was already linked to a node id. That happens when this phone read a HELLO over a
connection to the same address, or when the scanner saw that address with a known tag. The address-to-node map
lives only for the service run. The analyser maps the rest: `tag:` peers through
node_tag = first 3 bytes of SHA-256(node id), and `addr:` peers through the sender's matching `sent`/`hello`
rows (see `sim/mesh/README.md`).

## Deviations from SOS_MESH_PROTOCOL_V2

- HELLO and ACKS are served as single GATT values of at most 512 bytes (mesh-core
  `Wire.encodeHelloFitting` / `encodeAcksFitting`, see mesh-core README). If a full store's Bloom offer does not
  fit, the app re-encodes it with a higher false-positive rate (5%, then 20%): a peer may then skip a bundle
  this phone lacks, which a later contact recovers.
- The receiver's verdict travels in the ATT write response of the last BUNDLE write (0 = stored,
  `0x80` = refused). Only stored bundles count for `onSent`. If the last chunk of a framed message arrives
  but reassembly failed (a chunk was lost), the server also answers `0x80`, so the client never counts a
  lost bundle as stored.
- The client reads ACKS on every contact (when `acks` is on), as in the mesh-core README sequence.
- The spec 4.1 score update may come from the peer's advertisement instead of its HELLO (score quantised to
  1/255, see above). Without it, a phone that never reads the peer's HELLO would never update.
- Radio contact for `contactSeconds` and the per-contact `decided` set is the scanner's view (a peer seen
  within the last 30 s); one radio contact may contain several GATT sessions (30 s cooldown between them).

## Known limitations

- Not yet built or run in this repository (no Android SDK where it was written); expect a first round of
  compile fixes on a machine with the SDK. BLE behaviour differs between manufacturers: test on several.
- Some chipsets ignore hardware scan filters on 128-bit service data; on those phones scanning with the
  screen off may return nothing. Keep the screen on during trials if a phone never sees peers.
- Android may throttle or kill background BLE on aggressive OEM builds (Xiaomi, Huawei, some Samsung modes)
  unless the app is excluded from battery optimisation.
- Wake windows are aligned to wall-clock seconds (`WakeSchedule.isAwake`), so phones with badly wrong clocks
  overlap less. Uploads also need a correct clock (signature skew).
- If Android refuses every `startForeground` variant (connectedDevice + location, connectedDevice, untyped),
  the service records the reason in the status (Home screen: "Relay: ...") and stops itself. On some Android
  versions the system still raises "did not then call startForeground" for that start. The app cannot avoid this
  once startForeground itself throws. `MeshService.start` checks the permissions first to make it unlikely.
- The gateway score survives restarts (persisted every 60 s), but neighbour state, cooldowns and `decided`
  sets do not.
- Test traffic of priority P0 creates real incidents on the backend: use a test backend for trials.
- No WiFi Direct bulk transfer yet: P2 bundles travel over BLE like the rest (burst rule still applies).
- Credentials are entered by paste or typing; there is no built-in QR scanner.
