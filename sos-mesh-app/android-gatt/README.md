# android-gatt: BLE GATT SOS mesh app (from branch `sos`)

Imported from branch `sos` (last change f3fbc6c, 2026-10-08), previously at `Android_Studio/`.
This is the app that actually moves SOS messages between phones over BLE GATT
(epidemic gossip with a hop limit) and uploads them through a gateway phone.

## Talking to the backend

The gateway phone uploads to the merged backend's signed endpoints:
- `GatewayUploader` (when the phone gets internet): `POST /api/mesh/sync`, a batch of bundles
  (at most 500 per request). A message is marked delivered when its ack is `stored`, `merged`
  or `duplicate`; `rejected` acks are logged and retried on the next upload.
- `UploadWorker` (every 15 min): `POST /api/sosmesh`, one legacy message at a time.

Every request is signed by `network/SigningInterceptor.kt` (`X-Device-Id`, `X-Timestamp`,
`X-Signature` = HMAC-SHA256 of `"<timestamp>." + body`), the scheme in `backend/auth/devices.py`.
Unsigned requests are refused with 401.

Setup:
1. A dispatcher registers the phone: `POST /api/mesh/devices` (returns the device id and a secret, once).
2. Put them in `local.properties` (git-ignored) next to `settings.gradle.kts`:
   ```
   resqnet.apiBase=https://<your-host>/api/
   resqnet.meshDeviceId=<device id>
   resqnet.meshDeviceSecret=<secret>
   ```
   Without `resqnet.apiBase`, debug builds use `http://10.0.2.2:5000/api/` (the host from the emulator);
   plain HTTP is allowed only in debug builds (`src/debug/AndroidManifest.xml`).

The secret ends up in `BuildConfig`, which is fine for trials but not for real deployment: move it to
Keystore-backed storage (as `mesh-core`'s `GatewaySync` notes) before handing phones out.

## Not yet done
- The app still uses its own epidemic gossip, not `../mesh-core` (priorities, OfferHash, multi-tier ACKs).
- Never built in this repo yet (needs the Android SDK and JDK 17/21).

Excluded from the import: `.idea/` and `gradle/config.properties` (machine-specific `java.home`).
The original `POST /sosmesh/batch` endpoint (branch `sos`, tag `pre-merge/sos`) was not brought over:
it inserted incidents with raw SQL, bypassing ingest, authentication, deduplication and the trust gate.
