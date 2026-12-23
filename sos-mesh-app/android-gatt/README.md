# android-gatt: BLE GATT SOS mesh app (from branch `sos`)

Imported from branch `sos` (last change f3fbc6c, 2026-10-08), previously at `Android_Studio/`.
This is the app that actually moves SOS messages between phones over BLE GATT
(epidemic gossip with a hop limit) and uploads them through a gateway phone.

Not yet integrated with the rest of this repo:
- `network/ApiClient.kt` still points at a fixed tunnel URL and posts to `/sosmesh/batch`,
  an endpoint that exists only on branch `sos`. The merged backend accepts mesh uploads at the
  signed `/mesh/sync` instead.
- It does not use `../mesh-core` (priorities, OfferHash, multi-tier ACKs) yet.

Excluded from the import: `.idea/` and `gradle/config.properties` (machine-specific `java.home`).

The matching backend endpoint (`backend/routes/sos_mesh.py`, `POST /sosmesh/batch` on branch `sos`,
tag `pre-merge/sos`) was not copied: it inserts incidents with raw SQL, bypassing the shared ingest
service, authentication, deduplication and the trust gate. Re-implement it on `services/ingest`
(or move the app to `/mesh/sync`) when integrating.
