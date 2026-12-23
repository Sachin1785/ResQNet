# ResQNet architecture

Updated 2026-12-04 to match the code. Earlier versions described a Celery worker and PostGIS; neither
exists. Everything below is implemented unless marked *planned*.

## 1. Components

```mermaid
flowchart TB
    subgraph Channels["Report channels"]
        PWA["Field PWA<br/>citizen report, offline outbox"]
        SMS["SMS<br/>Twilio webhook, signed"]
        VOICE["Voice bot<br/>Gemini + ElevenLabs"]
        MESH["SOS Mesh gateway phones<br/>HMAC-signed /mesh/sync"]
        IOT["IoT nodes<br/>ESP32, Pi gateway, device key"]
    end

    subgraph API["API process: Flask + Flask-SocketIO (gevent)"]
        AUTH["JWT auth + roles"]
        INGEST["ingest_report()<br/>idempotency, 500 m dedup, escalation"]
        TRUST["trust engine"]
        LIFE["assignment lifecycle"]
        JOBQ["DB job queue"]
        VERIFY["verification pipeline<br/>IRD, matcher, Gemini"]
        RT["realtime.emit<br/>rooms by role and incident"]
    end

    DB[("SQLite WAL<br/>crisis_management.db")]
    IOTDB[("SQLite<br/>iot_sensors.db")]
    WORKER["Dispatch worker<br/>module2 solve_rounds or greedy fallback"]
    REDIS[("Redis<br/>optional message queue")]
    DASH["Command dashboard<br/>Next.js, deck.gl"]
    FIELD["Field PWA<br/>responder screens"]
    GEM["Gemini API"]

    PWA --> INGEST
    SMS --> INGEST
    VOICE --> INGEST
    MESH --> INGEST
    IOT --> INGEST
    IOT --> IOTDB
    AUTH --> INGEST
    INGEST --> DB
    INGEST --> TRUST
    JOBQ --> VERIFY
    VERIFY --> GEM
    VERIFY --> TRUST
    TRUST --> DB
    LIFE --> DB
    WORKER --> DB
    WORKER --> REDIS
    REDIS --> RT
    RT --> DASH
    RT --> FIELD
```

Notes on the diagram: the worker reaches the API's Socket.IO either through Redis (when `REDIS_URL`
is set) or through `POST /internal/emit` with a shared secret.

## 2. Report lifecycle

1. **Intake.** Each channel parses its own format, then calls `services.ingest.ingest_report`. In one
   `BEGIN IMMEDIATE` transaction it checks the idempotency key (`report_events(source, external_id)`:
   PWA client id, Twilio MessageSid, mesh msg_id), finds the nearest active incident of the same type
   within 500 m and 24 h (bounding-box prefilter, then Haversine), merges or creates, writes the
   timeline and notification rows, and recomputes trust. After commit it emits `incident_created`
   (or `incident_merged`) to dispatch and responders, and a details-free refresh hint to citizens.
2. **Trust.** `services.trust.compute_trust` is a pure function (see its docstring for the rule order).
   States: `pending`, `trusted`, `unverified`, `suspected_fraud`, `dispatcher_confirmed`. The derived
   `dispatchable` flag is what the worker reads.
3. **Verification.** A photo upload strips EXIF (keeping a summary), stores a dHash, and enqueues a
   `verify_attachment` job in the same transaction. The job runs the recycled-image check, the
   recapture model if configured, the matcher if configured (shadow or primary), and Gemini. Each
   model's verdict is a `verifications` row; the primary one feeds trust. Transient Gemini failures
   retry with backoff; the last attempt records `error`, which leaves the incident `unverified` for
   a human.
4. **Review.** Dispatchers work the review queue (suspected fraud, unverified, pending) and confirm
   or reject. Both are logged with the dispatcher's name.
5. **Dispatch.** Every 3 s the worker loads dispatchable active incidents with open team slots.
   Slots are filled by `dispatched/accepted/en_route/on_scene/completed` assignments, so a unit that
   completes never triggers a re-dispatch. Recently declined and already-served pairs are excluded.
   Assignments are created in one transaction; events go out after commit.
6. **Field.** Responders accept or decline, then mark en route, on scene and complete. Completing the
   last active assignment moves the incident to `pending_review`; dispatch confirms the resolution.
   GPS arrives over Socket.IO every 10 s; the server broadcasts it to dispatch and the unit's incident
   room, persists at most every 30 s, and evaluates geofences and nearby critical incidents.

## 3. Real-time rooms

| Room | Members | Typical events |
|---|---|---|
| `dispatch` | dispatchers, admins | everything operational, `review_required`, `geofence_alert` |
| `responders` | responders | `incident_created`, `personnel_assigned`, `broadcast_received` |
| `citizens` | citizens | refresh hints, public alerts, geofence changes |
| `user_<id>` | one user | `geofence_alert`, `proximity_alert` |
| `incident_<id>` | dispatch + units assigned to that incident | `message_received`, teammates' locations |

## 4. Data model (schema v2)

Core tables: `users` (hashed passwords, roles), `incidents` (+ `trust_state`, `trust_override`,
`dispatchable`, `ai_severity_suggestion`, `location_confidence`), `personnel`, `resources`,
`incident_timeline`, `communications`, `attachments` (+ `sha256`, `phash`, `exif_json`), `alerts`,
`geofence_zones`, `notifications`.
New in v2: `report_events`, `verifications`, `assignments`, `jobs`, `devices`, `mesh_bundles`,
`revoked_tokens`, `schema_migrations`. All timestamps are ISO-8601 UTC with `Z`.
`database.init_db()` creates v2 directly or upgrades a v1 database in place (hashes passwords,
maps role `user` to `dispatcher`, converts timestamps, backfills assignments).

## 5. Security boundaries

* JWT access tokens (15 min) and single-use refresh tokens (7 days, revocable). Socket.IO rejects
  connections without a valid token.
* Role matrix: citizen, responder, dispatcher, admin (`backend/auth/decorators.py`; the RBAC test
  asserts every route is either guarded or explicitly public).
* Public routes authenticate the caller differently: Twilio signature (`/sms/webhook`), HMAC device
  signature (`/mesh/sync`, `/sosmesh`), device key (`/iot/stream`), shared secret (`/internal/emit`),
  signed URL (`/uploads`).
* Rate limits on login, registration, report creation, uploads and device endpoints.

## 6. Planned, not built

* PostgreSQL + PostGIS (trigger: more than one API process, or measured lock contention; see
  [capacity.md](capacity.md)).
* Ed25519 device keys instead of HMAC shared secrets.
* A learned dispatch scorer that beats the analytic score (the current training run fails its gate;
  see `resqnet-module2/docs/NEURAL_SCORER.md`).
