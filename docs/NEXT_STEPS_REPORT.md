# ResQNet: Current State & Next Steps Report

*Investigation date: 2026-12-02. Read-only review of the working tree (the git repo has no commits yet, so every file is untracked).*
*Evidence convention: `path:line` references point to the code as it stands. Anything marked **(inference)** was reasoned from code or library behaviour, not observed at runtime. No backend or frontend was executed: Python deps are not installed and there are no venvs. All Python files were parsed with `ast` and none have syntax errors.*

---

## 1. Executive summary

ResQNet is a crisis-response platform made of:
- a Flask + Socket.IO backend on SQLite,
- a Next.js command dashboard,
- a Next.js PWA with two modes (responder and citizen),
- several ingestion channels: web, Twilio SMS, an HTTP endpoint for SOS-mesh messages, IoT sensors, and a voice bot,
- a separate allocation library (`resqnet-module2`) that runs Hungarian matching plus an LP flow solver, driven by a background worker.

**Maturity:** a working, demo-able hackathon prototype. It is not yet a trustworthy system.
- **What works today:** incident ingestion, the live map, assignment, resolution, async photo checking by Gemini, and auto-dispatch.
- **No real security.** There is no enforced authentication anywhere. Passwords are stored in plaintext. A live Gemini key sits in a source file.
- **Some pillars are absent.** The Android SOS mesh app, the ResQNetMatcher model and code, IRD, and PostgreSQL/PostGIS appear only in documents. None of them is in the repo.
- **Fraud is not gated.** The dispatch worker auto-assigns responders to every `active` incident, including ones the AI flagged as fake.
- **The "GNN" scorer never runs in production.** A domain-name mismatch disables it at load.
- **There are no tests** for the backend or the frontends, and no CI.

**Top 5 priorities**
1. **Lock it down.** Hash passwords, issue signed tokens, and enforce RBAC on REST and Socket.IO. Verify Twilio signatures. Remove the committed API key and rotate it.
2. **Close the trust loop.** Add explicit verification states, run verification per attachment, gate dispatch on trust, and rate-limit public ingestion.
3. **Fix real-time and data-integrity bugs.** Missing `incident_created` emits, the worker's silent DB writes, non-atomic dedup, mixed timestamp formats, the Delhi geocode fallback, and the "mission complete leads to re-dispatch" loop.
4. **Bring ResQNetMatcher into the repo** as a versioned inference service. Run it in shadow mode next to Gemini, with a threshold calibrated for precision.
5. **Build a test and CI baseline.** Add pytest coverage for ingestion, dedup and lifecycle, add GitHub Actions, and turn off `ignoreBuildErrors`.

---

## 2. System overview

### 2.1 Architecture (as built)

There are five deployable processes:
- the Flask API and Socket.IO hub on `:5000` (`backend/app.py`),
- a separate **AI dispatch worker** process (`backend/ai_dispatch_worker.py`), which polls SQLite every 3s and imports `resqnet-module2`,
- a FastAPI **simulation** WebSocket server on `:8000` (`resqnet-visualizer/backend`), which replays synthetic Mumbai scenarios,
- the Next.js **dashboard** (`crisis-command-dashboard`), with a Live mode (Leaflet, REST and Socket.IO) and a Simulation mode (deck.gl over WS `:8000`),
- the Next.js **PWA** (`field-responder-ui`), which serves both `/responder` and `/user` (citizen).

Other pieces:
- An abandoned-looking **Spring Boot** port (`java backend/`) also exists. No frontend points at it **(inference)**.
- IoT hardware posts through `scripts/raspberry_pi_gateway.py`.
- Storage is two SQLite files in WAL mode: `crisis_management.db` and `iot_sensors.db` (`backend/config.py:11-14`).

```mermaid
flowchart LR
    subgraph Ingest["Ingestion channels"]
        WEB["PWA citizen report"]
        SMS["Twilio SMS"]
        MESH["SOS mesh gateway - Android app NOT in repo"]
        IOT["ESP32 via Raspberry Pi"]
        VOICE["Voice bot - does not create incidents"]
    end
    subgraph Core["Flask + Socket.IO :5000"]
        API["REST /api/*"]
        WS["Socket.IO hub"]
        DB[("SQLite WAL x2")]
    end
    WORKER["AI dispatch worker - separate process"]
    LIB["resqnet-module2 allocator"]
    GEM["Gemini gemini-flash-latest"]
    DASH["Command dashboard :3000"]
    PWA["Responder PWA :3001"]
    SIM["FastAPI sim server :8000"]
    WEB --> API
    SMS --> API
    MESH --> API
    IOT --> API
    VOICE --> GEM
    API --> DB
    API --> GEM
    API --> WS
    WS --> DASH
    WS --> PWA
    WORKER --> DB
    WORKER --> LIB
    SIM --> LIB
    SIM --> DASH
```

### 2.2 End-to-end incident flow (actual behaviour)

| # | Step | What really happens | Where |
|---|---|---|---|
| 1 | Report | The citizen PWA sends `POST /api/incidents` with JSON containing type, severity (low/medium/high only) and GPS. No auth. | `field-responder-ui/components/user/report-incident.tsx:125`, `backend/routes/incidents.py:198` |
| 2 | Dedup | Looks for same-`type`, `status='active'` incidents created in the last 24h. The first one within 500m (Haversine in Python) is merged: `report_count++`, and severity is upgraded if the new report is higher. This is not inside a transaction. | `incidents.py:214-282` |
| 3 | Create | INSERT plus a timeline row plus a DB `notifications` row. **No Socket.IO event is emitted.** | `incidents.py:284-328` |
| 4 | Photo | A second call, `POST /incidents/:id/upload`, saves the file and then starts a `threading.Thread` for verification. The response does not wait on it. | `incidents.py:446-567` |
| 5 | Verify | Gemini `gemini-flash-latest` returns `is_verified ∈ {1,0,-1}`, `confidence_score`, and `analysis`, which are written with `BEGIN IMMEDIATE` and retried 5×. `severity_estimate` is computed but discarded. | `utils/ai_utils.py:26-102`, `incidents.py:479-552` |
| 6 | Assign | Either the dispatcher uses `POST /incidents/:id/assign`, the responder self-assigns with `POST /personnel/:id/assign`, or the **worker** auto-assigns every 3s. The worker ignores `is_verified`. | `incidents.py:391`, `personnel.py:349`, `ai_dispatch_worker.py:146-190` |
| 7 | Respond | The PWA routes with leaflet-routing-machine (public OSRM demo server) and PUTs GPS to `/personnel/:id/location` every 10s. | `components/map-section.tsx:96`, `hooks/use-responder-location.tsx:48` |
| 8 | Resolve | The responder calls `/resolve`, which sets `pending_review`. The dispatcher confirms with `confirm=true`, which sets `resolved` and releases units. Emits `incident_updated`, `incident_resolved`, `personnel_status_updated`, `communication_received`. | `incidents.py:625-792` |

---

## 3. Current-state inventory

### 3.1 Repository map

```text
/
├── backend/                     Flask API + Socket.IO + AI worker (Python 3.13; pyproject.toml + uv.lock; stale requirements.txt)
│   ├── app.py                   app, blueprints, Socket.IO handlers, startup seeding
│   ├── ai_dispatch_worker.py    polling dispatch daemon (imports ../resqnet-module2)
│   ├── config.py, database.py, iot_database.py
│   ├── routes/                  auth, incidents, personnel, resources, alerts, comms, analytics,
│   │                            notifications, sms, sos_mesh, iot, voice_bot
│   ├── utils/                   ai_utils (Gemini), file_utils, geo_utils, analytics_utils, notification_utils
│   ├── voice_emergency_bot.py   local CLI voice bot (pyaudio); a different copy lives in scripts/
│   └── Dockerfile               python:3.13-slim, `python app.py`
├── crisis-command-dashboard/    Next.js 16.0.10, React 19.2, Tailwind 4, Leaflet, deck.gl 9, Recharts, socket.io-client
├── field-responder-ui/          Next.js PWA (manifest + hand-written sw.js), Leaflet + leaflet-routing-machine
├── resqnet-module2/             allocator library: Hungarian rounds, MCFP LP, EvolveGCN/Transformer scorer, sims, 13 pytest tests
│   └── weights/                 resqnet_scorer.pt (1 MB) + manifest.json
├── resqnet-visualizer/          FastAPI WS sim bridge (backend) + a standalone Next.js viewer (frontend)
├── java backend/                Spring Boot + SQLite port (contains a committed API key and a .db file)
├── scripts/                     raspberry_pi_gateway.py, simulate_iot*.py, voice_emergency_bot.py
└── docs/                        ARCHITECTURE.md, cloud/microservices specs, mermaid diagrams
```

**Not present anywhere in the repo:** the Android/SOS mesh app, `ResQNet_Image_Description_Verification.ipynb`, any SigLIP/ResQNetMatcher code or checkpoint, IRD code, `ResQNet_System_Architecture.puml`, `ResQNet_AI_Pipeline.bpmn`, the SOS Mesh design doc, `terraform/` (listed in README), `.github/` workflows, and docker-compose.

### 3.2 Per-component status

| Component | Status | Key files | Known limitations |
|---|---|---|---|
| **Backend API** | 🟡 Functional prototype | `backend/app.py`, `routes/*.py` | No auth enforced. Raw `sqlite3` with no migrations. `debug=True` on `0.0.0.0` (`app.py:407`). No logging framework (`print`). Duplicate route `GET /personnel/user/<id>` (`personnel.py:54` and `:242`; the second is dead). |
| **Auth / RBAC** | ❌ Effectively absent | `routes/auth.py` | Plaintext passwords compared in SQL (`auth.py:27-30`). Tokens live in an in-memory dict (`auth.py:10`) and are lost on restart. `verify_token` is never called by any route. Roles are only `user` and `responder` (`database.py:27`), with no dispatcher role. Frontends store the token but never send it. |
| **Dashboard** | 🟡 Good UI, weak data sync | `app/page.tsx`, `components/*`, `lib/api.ts`, `hooks/use-websocket.ts` | No login. Never subscribes to `incident_created` (`page.tsx:322-336`), so new web, mesh and IoT incidents appear only on unrelated refreshes. Shows `cancelled` incidents as active (`page.tsx:163`). Mis-renders UTC timestamps (`page.tsx:152`). `typescript.ignoreBuildErrors: true`. |
| **Responder PWA** | 🟡 | `app/responder`, `components/mission-view.tsx`, `map-section.tsx`, `comms-view.tsx` | GPS pulse goes over REST, not Socket.IO. Routing depends on the online OSRM demo server. Chat is global broadcast only; the backend supports incident rooms but no UI uses them. `NavigationCard` is hard-coded ("2.1 km / 6 min") but unused. "Complete" sets status to `available` without resolving, so the worker re-dispatches (see F-11). |
| **Citizen mode** | 🟡 | `components/user/*` | Cannot choose `critical` severity (`report-incident.tsx:287-289`). No offline queue. No self-registration endpoint; citizens are seeded users. |
| **Offline / SW** | 🟡 Shell cache only | `public/sw.js` | Cache-first forever on `field-responder-v1`, so app updates are never picked up. No background sync, no IndexedDB outbox, no offline map tiles. |
| **SMS gateway** | 🟡 Works, unsafe | `routes/sms.py` | No Twilio signature check. No dedup. No rate limit. The geocode URL is not encoded (`sms.py:25`). Unknown locations silently become **Delhi** (`sms.py:20,35`). Blocking 5s geocode in a request handler. Emits `incident_created` (the only path that does). |
| **SOS mesh (server side)** | 🟡 Single-message HTTP ingest | `routes/sos_mesh.py` | Endpoint is `POST /api/sosmesh`, not `/mesh/sync`. One message per request, no batch. No auth or device identity. `msg_id` idempotency only works within the matched nearby incident. No severity escalation. Crashes on string lat/lng (`sos_mesh.py:326`). No socket emit. |
| **SOS mesh (Android)** | ❌ Not in repo | none | See §3.3. |
| **AI verification** | 🟡 Gemini-only, thread-per-upload | `utils/ai_utils.py`, `incidents.py:479-552` | `is_verified=0` means both "pending" and "unverified". Each new photo overwrites the incident-level verdict. `severity_estimate` is dropped. Leaks a SQLite connection (`with get_db_connection()` does not close). No retry when the Gemini call fails. Model is the alias `gemini-flash-latest`, so it is unpinned. |
| **ResQNetMatcher** | ❌ Not in repo | none | Exists only in Colab (per your description). No inference code, no checkpoint, no integration. |
| **IRD** | ❌ Not started in code | none | Research phase. |
| **Dispatch worker** | 🟡 Runs, but semantics are wrong | `ai_dispatch_worker.py`, `resqnet-module2/resqnet/core/dispatch_rounds.py` | Neural scorer disabled (F-08). Dispatches unverified and fake incidents (F-07). MCFP grid hard-coded to a Mumbai bbox (`:95-96`) while SMS defaults to Delhi. No Socket.IO notification. The "fallback" path crashes (F-19). |
| **Allocator library** | 🟡 Research code | `resqnet-module2/` | Hungarian (`scipy.linear_sum_assignment`) and MCFP (`scipy.linprog`) are real. `MARLController` is a fixed penalty heuristic with no learning (`middle_loop/marl_controller.py`). Neural weights were trained on 64 scenarios (`weights/manifest.json`). `BENCHMARK_RESULTS.md` contains placeholder numbers ("example numbers to pass the structure"). |
| **Analytics** | 🟡 Basic | `routes/analytics.py`, `utils/analytics_utils.py`, `components/right-sidebar.tsx` | Counts plus response-time stats. No heatmaps. 60s polling. |
| **Geofencing / proximity** | 🟡 Backend only | `routes/alerts.py`, `utils/geo_utils.py` | CRUD and point-in-circle checks exist. No UI creates zones. The citizen app only reads them (`nearby-alerts.tsx:64`). Breach detection is client-reported (`geofence_breach` socket event, unauthenticated). |
| **IoT** | ✅ Works (extra pillar) | `routes/iot.py`, `scripts/` | Unauthenticated. Unknown nodes auto-register at Delhi coordinates (`iot.py:47-50`). The gateway script hard-codes an ngrok URL. |
| **Voice bot** | 🟡 Talks, doesn't record | `routes/voice_bot.py`, `components/user/voice-bot.tsx` | Tells callers "Your report has been recorded", but **no incident is ever created**. Creates the Gemini client at import with a possibly-`None` key (`voice_bot.py:17`), which may crash app start when the key is missing **(inference)**. |
| **Simulation stack** | ✅ Demo-ready | `resqnet-visualizer/backend`, dashboard `components/simulation/*` | Synthetic Bandra/Mumbai data. `start_simulation_server.bat` hard-codes `D:\Codeathon\...`. |
| **Ops** | ❌ | `backend/Dockerfile` | No compose, no CI, no frontend images, no backups, no monitoring. `requirements.txt` lacks twilio, google-genai, requests and elevenlabs, so `pip install -r` produces an app that fails on import. |

### 3.3 SOS mesh module map (design vs repo)

The Android app does not exist in this repository. The only mesh-related code is the server endpoint `backend/routes/sos_mesh.py` and a 10-line stub `resqnet-module2/resqnet/telemetry/mesh_sync.py`, which appends to a list and is unused.

| Design module | Status | Notes |
|---|---|---|
| GossipEngine (P0/P1/P2 probabilistic forwarding) | ❌ Missing | |
| AdaptiveFlooding | ❌ Missing | |
| RelayPrioritization (battery-aware) | ❌ Missing | |
| WakeScheduler | ❌ Missing | |
| BurstHandoff (WiFi Direct) | ❌ Missing | |
| GroupOwnerPriority | ❌ Missing | |
| BundleStore (DTN store-carry-forward) | ❌ Missing | No `mesh_bundles` table either. |
| OfferHash | ❌ Missing | `MeshSync.broadcast_offer` is a list append and is unused. |
| MultiTierAck | ❌ Missing | The server returns `created`/`merged`/`already_exists`, which a gateway could relay as an ACK. |
| GatewaySync | 🟡 Server half only | `POST /api/sosmesh`: single message, no auth, no batch. |
| DegradedAllocator | 🟡 / 🔀 | Not a mesh module in code. The worker's import-failure "fallback" is broken (F-19). |

### 3.4 ML / AI inventory

- **Gemini path:** `utils/ai_utils.py` uses one multimodal prompt that returns JSON. It parses with the regex `\{.*\}` and maps `is_fake` to −1 and `is_verified` to 1. The same model alias appears in `routes/voice_bot.py:15` and `java backend/.../GeminiService.java:50`.
- **ResQNetMatcher:** none of the items you described are present: `make_claim_pair`, cross-image negatives, the generic-claim filter, the 70/15/15 image-level split, the frozen backbone, loss weighting, early stopping, or `resqnet_matcher_v2_best.pt`. **The trained model is not integrated anywhere.** The gap analysis is in Phase 2.
- **Dispatch neural scorer:** EvolveGCN + PairwiseTransformerScorer (`resqnet-module2/resqnet/inference/neural_scorer.py`). Weights are validated only on synthetic regret (`val_regret 0.05`, n_train 64). They are disabled at runtime (F-08).

---

## 4. Claimed vs. actual

Legend: ✅ implemented · 🟡 partial · ❌ missing · 🔀 differs from docs

| Claim (source) | Status | Evidence |
|---|---|---|
| SQLite in WAL mode (your brief, `docs/diagrams/architecture.mmd`) | ✅ | `database.py:9`, `iot_database.py`, worker `:51` |
| PostgreSQL + PostGIS, `ST_DWithin`, ACID dispatch (README §5, mesh design doc, `docs/distributed_microservices_architecture_spec.md`) | ❌ 🔀 | No psycopg, SQLAlchemy or PostGIS anywhere in code. Distance is computed in Python (`geo_utils.py`). README "Getting Started" asks for `createdb` and `CREATE EXTENSION postgis`, which nothing uses. |
| `mesh_bundles` table | ❌ | Schema in `database.py:15-233` has no such table. |
| MARL resource allocator (README §1, design doc) | 🔀 | `MARLController.apply_strategic_guidance` is a deterministic penalty and bonus on MCFP flows. Actor, critic and replay buffer exist but are only used in tests and scripts. No trained policy runs. |
| EvolveGCN-GAT in live dispatch (README, ARCHITECTURE §6 "Implemented & Integrated") | 🔀 | Disabled by domain mismatch (F-08). |
| Hungarian MWM + MCFP LP | ✅ | `core/dispatch_rounds.py` (`linear_sum_assignment`), `middle_loop/hlp_agent.py` (`linprog`) |
| Rawlsian / Gini fairness | 🟡 | `core/fairness.py` exists. In the worker, utility is computed on a 1×1 tensor per pair inside `try/except: pass` (`ai_dispatch_worker.py:249-258`), so it cannot express cross-district equity **(inference)**. |
| Gemini Flash 1.5/2.0 (README in brief) | 🔀 | Calls `gemini-flash-latest`, a moving alias (`ai_utils.py:20`). |
| JWT auth with dispatcher/responder RBAC (brief) | ❌ 🔀 | Opaque random token, in-memory, never enforced. No dispatcher role. |
| Gevent | 🟡 | Dependency only. No `monkey.patch_all()` and no `async_mode` in `app.py:22`. |
| `BEGIN IMMEDIATE` concurrency control | 🟡 | Only in the verification write-back (`incidents.py:507`) and the worker (`:282`). Not in ingestion or dedup. |
| 500m dedup + severity escalation | 🟡 | Web: dedup and escalation. Mesh: dedup only. SMS and voice: none. IoT: by `system_id`. |
| Async verification that never blocks creation | ✅ | Thread per upload. No queue and no retry. |
| Celery verification worker (`docs/ARCHITECTURE.md`, `architecture.mmd`) | ❌ | No Celery anywhere in code. |
| Photo authenticity / fraud / severity / confidence | 🟡 | Single Gemini prompt. Severity is discarded. No EXIF or recapture signals. |
| ResQNetMatcher replacing Gemini | ❌ | Not in repo. |
| IRD (moiré) | ❌ | Not in repo (expected: research phase). |
| In-house disaster classification / severity ranking | ❌ | Type comes from the reporter. Severity comes from reporter or keywords. |
| SMS: keyword NLP + Nominatim + confirmation with reference ID | ✅ | `sms.py:37-155`. It does reply `Incident #<id>`. |
| Twilio webhook security | ❌ | No `RequestValidator`. |
| SOS mesh gateway → `/mesh/sync` | 🔀 | Actual route is `POST /api/sosmesh`, single message. |
| Android BLE + WiFi Direct mesh, gossip, DTN, ACKs | ❌ | See §3.3. |
| "Graceful switch to Bluetooth Mesh" | ❌ | No connectivity detection or fallback in the PWA. |
| GPS pulse every 10s over Socket.IO | 🔀 | Every 10s, but via REST `PUT /personnel/:id/location` (`use-responder-location.tsx:27`). The socket `location_update` handler exists but no UI calls it. |
| Mission view with routing + ETA | ✅ | leaflet-routing-machine, using the default OSRM demo server, which requires internet. |
| Incident-scoped chat | 🔀 | The backend has rooms and `new_message`. Both UIs only use global `broadcast_message`. Nothing listens for `message_received`. |
| Evidence gallery | ✅ | `components/evidence-gallery.tsx`, `GET /api/attachments` |
| Analytics (Recharts) | ✅ | `right-sidebar.tsx`, `/api/analytics/*` |
| Geofencing + proximity alerts | 🟡 | Backend CRUD and checks exist, `/alerts/nearby` exists. No zone-creation UI and no automatic breach evaluation. |
| Heatmaps (README §4, landing page) | ❌ | No heatmap layer in any map component. Landing page copy only. |
| FastAPI WS + deck.gl sim dashboard | ✅ | `resqnet-visualizer/backend/app/main.py:28`, `components/simulation/DeckGLMap.tsx` |
| `terraform/`, AWS/GCP IaC (README) | ❌ | Directory absent. |
| Benchmarks (`resqnet-module2/docs/BENCHMARK_RESULTS.md`) | ❌ | Self-declared placeholder numbers. |
| "Proprietary" license (README) | 🔀 | No LICENSE file. See §5.6 for third-party terms. |

**SQLite vs PostgreSQL verdict:** the system as built is 100% SQLite (WAL). PostgreSQL/PostGIS, `mesh_bundles`, Kafka/Redis and multi-region deployment are target-architecture documents only. My recommendation (Phase 3, R-3) is to keep SQLite for the demo, but add a data-access layer and migrations now, so that the Postgres move later is a config change.

---

## 5. Findings

Severity: **Critical** = exploitable or unsafe in a live demo · **High** = wrong behaviour in core flows · **Med** = correctness or debt that will bite · **Low** = hygiene.

### 5.1 Security

| ID | Sev | Finding | Evidence | Fix |
|---|---|---|---|---|
| F-01 | Critical | A live Gemini API key is hard-coded in a source file inside an untracked repo. The first `git add .` would commit it. | `java backend/src/main/resources/application.properties:16` (value not reproduced here) | Revoke and rotate the key in Google AI Studio. Replace with `${GEMINI_API_KEY}`. Add `java backend/**/application*.properties` overrides and `*.db` to the root `.gitignore`. Delete or archive `java backend/` if unused. Run `gitleaks` before the first commit. |
| F-02 | Critical | No authentication is enforced on any REST route or Socket.IO event. Anyone can create, resolve or cancel incidents, assign units, broadcast notifications, spoof chat senders, or move responders on the map. | `routes/*.py` (no decorator anywhere). `auth.py:189` `verify_token` is unused. Socket handlers are at `app.py:132-311`. | Add `backend/auth/` with `require_auth(roles=[...])`. Issue signed JWTs (PyJWT, `SECRET_KEY` from env, 15-min access plus refresh). Validate in `@socketio.on('connect', auth)` and reject anonymous sockets. Have frontends send `Authorization: Bearer` (`lib/api.ts` `fetchAPI`) and `io(url, {auth:{token}})`. |
| F-03 | Critical | Passwords are stored and compared in plaintext. Seed credentials are `password123`. | `auth.py:27-30`, `auth.py:148-157`, `database.py:255-273` | Use `werkzeug.security.generate_password_hash`/`check_password_hash`. Add a migration that rehashes on first login. Seed from env, or random values printed once. |
| F-04 | Critical | There is no RBAC model. Roles are `user`/`responder`, and dispatchers are `user`, the same as citizens. The dashboard has no login at all. | `database.py:27`, `crisis-command-dashboard/app/page.tsx` | Add roles `citizen`, `responder`, `dispatcher`, `admin` (CHECK constraint plus migration). Gate the dashboard behind dispatcher login. Map endpoints to roles: assign, resolve-confirm, broadcast and geofence-create are dispatcher-only. Location and status updates are restricted to the caller's own personnel record. |
| F-05 | High | The Twilio webhook is unauthenticated. Anyone can POST forged SMS reports with arbitrary `From`. | `sms.py:77` | Use `twilio.request_validator.RequestValidator(TWILIO_AUTH_TOKEN).validate(url, request.form, request.headers['X-Twilio-Signature'])` and return 403 on failure. Handle the proxy/ngrok URL with `ProxyFix`. |
| F-06 | High | PII is exposed unauthenticated. `GET /api/auth/users` lists every user's email and phone. `GET /api/incidents` returns `reporter_phone`. `/uploads/<path>` serves victim photos with guessable paths. Photos keep EXIF GPS. | `auth.py:111-131`, `incidents.py:61-129`, `app.py:78-80`, `file_utils.py:136` | Remove or guard `/auth/users`. Strip `reporter_phone` for non-dispatchers. Serve uploads through an authenticated route with random UUID filenames. Strip EXIF on save (Pillow re-encode) after extracting it to a restricted `attachments.exif_json` column for fraud signals. |
| F-07 | High | **Fraud is not gated.** The worker dispatches every `active` incident, including `is_verified = -1` ("FAKE/FRAUD"). Combined with F-02 and F-05, a script can drain every responder. | `ai_dispatch_worker.py:146-164` | Introduce a `trust_state` (see R-1.2). The worker selects only `trust_state IN ('trusted','pending_low_risk')`, or requires human confirm for `suspected_fraud`. Add per-IP and per-phone rate limits (Flask-Limiter) on `POST /incidents`, `/sms/webhook`, `/sosmesh`, `/iot/stream`. |
| F-08 | High | The EvolveGCN neural scorer never loads in production. The worker requests `domain="knn"` but the manifest lists only `["mixed"]`. | `ai_dispatch_worker.py:78`, `neural_scorer.py:38`, `weights/manifest.json` (`"domains": ["mixed"]`) | Either pass `domain="mixed"` or add `"knn"` after validating on knn scenarios. Log the scorer status at startup through `logging` (currently `logger.info` with no handler configured, so the reason is invisible). Mark ARCHITECTURE.md §6 accordingly until fixed. |
| F-09 | Med | `CORS_ORIGINS='*'` together with `supports_credentials=True`, and Socket.IO also allows `*`. | `config.py:25`, `app.py:19,22` | Read the allowed origins from env (`CORS_ORIGINS=https://dash...,https://pwa...`). |
| F-10 | Med | `debug=True, allow_unsafe_werkzeug=True` on `0.0.0.0`, and the default `SECRET_KEY` fallback. | `app.py:407`, `config.py:22` | Use `debug=os.getenv('FLASK_DEBUG')=='1'`. Fail fast if `SECRET_KEY` is unset outside dev. |
| — | Low | SQL injection surface is small. Every query binds parameters. The dynamic `UPDATE` uses whitelisted columns (`incidents.py:348-375`). | | Keep the pattern. Add `int()` coercion on `limit` (`incidents.py:20`). |

### 5.2 Correctness and data integrity

| ID | Sev | Finding | Evidence | Fix |
|---|---|---|---|---|
| F-11 | High | **Re-dispatch loop.** In the PWA, "Complete" sets personnel to `available` and clears the assignment, but the incident stays `active`. Within 3s the worker re-dispatches someone, possibly the same responder. | `mission-view.tsx:155`, `personnel.py:204-219`, `ai_dispatch_worker.py:154` | "Complete" should call `/incidents/:id/resolve` (which sets `pending_review`), then release. Alternatively, add an assignment-level state (`assignments` table, see R-1.4) so completion is per-unit and the incident's slot is closed. |
| F-12 | High | **Real-time gaps.** `POST /incidents` (web), `/sosmesh` and IoT never emit `incident_created`. The worker (a separate process) emits nothing. The dashboard doesn't listen for `incident_created` even when SMS sends it. New incidents and AI assignments appear only on incidental refresh. | `incidents.py:316-322`, `sos_mesh.py:349`, `iot.py:126-178`, `page.tsx:322-336` | Emit `incident_created`/`incident_updated` from every ingestion path. Make the worker publish through Flask-SocketIO's external emitter: `SocketIO(message_queue='redis://...')`. Without Redis, the worker can call an internal authenticated `POST /internal/events` endpoint. Subscribe the dashboard to `incident_created`. |
| F-13 | High | **Dedup is not atomic.** SELECT, loop and INSERT run without a write lock, so two concurrent reports 50m apart both create incidents. The same applies to mesh. | `incidents.py:208-313`, `sos_mesh.py:193-346` | Wrap each in `BEGIN IMMEDIATE ... COMMIT`. Extract `services/ingest.py::ingest_report(source, payload)` used by web, SMS, mesh and voice, so dedup and escalation live in one place. Pre-filter with a bounding box (`geo_utils.get_bounding_box`) plus an index on `(type,status,lat,lng)`. |
| F-14 | High | **SMS location fallback to Delhi.** Ungeocodable SMS land at 28.6139, 77.2090 with no flag. The query string is not URL-encoded (`&`/`#` in a message breaks it). Usage violates Nominatim policy at volume. | `sms.py:20,25,35` | Pass `params={'q':...}`. On failure, store `lat/lng NULL` plus `location_confidence='none'`, put the incident in a "needs location" queue, and reply asking for a landmark. Add a region bias (`countrycodes=in`, `viewbox`). Cache results. Plan for a self-hosted Nominatim or a paid geocoder. |
| F-15 | Med | **Mixed timestamp formats and time zones.** The web path writes local `isoformat()` ("T"). SMS, mesh and IoT write SQLite `CURRENT_TIMESTAMP` (UTC, space). The 24h dedup cutoff compares these lexicographically, so same-date rows in UTC format are excluded and there is a 5.5h IST/UTC skew. The dashboard parses UTC strings as local. | `incidents.py:215,284`, `sms.py:98`, `page.tsx:152` | Store UTC ISO-8601 with `Z` everywhere (`datetime.now(timezone.utc).isoformat()`). Add a one-off migration that normalises existing rows. Compare with `julianday()`. |
| F-16 | Med | **Verification is incident-level and last-write-wins.** Any later photo, including from a merged duplicate report, overwrites `is_verified`. `0` is ambiguous (pending vs not verified). `severity_estimate` is dropped. | `incidents.py:510-519`, `ai_utils.py:89` | Add a `verifications` table (attachment_id, model, model_version, verdict, score, raw_json, latency_ms, created_at). Derive the incident `trust_state` by aggregation (R-1.2). Store `ai_severity_suggestion` separately. Never auto-override reporter severity without dispatcher accept. |
| F-17 | Med | **Connection leaks.** `with get_db_connection() as conn` commits or rolls back but does **not** close sqlite3 connections. | `incidents.py:484,505` | Use `contextlib.closing(...)` or a helper `db_tx()` context manager that closes the connection. |
| F-18 | Med | **Mesh idempotency is location-scoped.** A replayed `msg_id` after the incident is resolved, or arriving through a different gateway when the first match differs, creates a new incident. `f"{lat:.4f}"` crashes on string input. | `sos_mesh.py:213-251,326` | Add a `mesh_messages(msg_id PRIMARY KEY, incident_id, gateway_id, received_at, payload)` table and `INSERT OR IGNORE` first. Validate types with pydantic/marshmallow. |
| F-19 | Med | **Worker "fallback" is broken.** If the `resqnet` imports fail, `role_to_agency` and `solve_rounds` are undefined, so every cycle raises `NameError`, which is caught and printed. Nothing is dispatched. | `ai_dispatch_worker.py:28-38,170,202,268` | Implement a real `GreedyFallbackAllocator` (nearest available with role affinity) in `backend/dispatch/fallback.py` and use it when `GNN_AVAILABLE` is False. Add a test. |
| F-20 | Med | **Manual assign ignores availability.** It can double-book a unit already en route to another incident. Status vocabulary is inconsistent: `en-route` / `responding` / `on-scene` / `deployed`. | `incidents.py:408-425`, `ai_dispatch_worker.py:302`, `:334` | Add a `WHERE status='available'` guard, return conflicts, and define enums in one module (`backend/domain/states.py`) shared with the TS clients. |
| F-21 | Med | **Voice reports are lost.** The bot says "Your report has been recorded" but never creates an incident. | `voice_bot.py:20-40`, `components/user/voice-bot.tsx` | At conversation end, extract structured JSON (type, location, victims) with Gemini, then call `ingest_report(source='voice')`. Require geolocation from the browser. |
| F-22 | Low | Duplicate route `GET /personnel/user/<int:user_id>` (the second definition is dead code). | `personnel.py:54`, `:242` | Delete one. |
| F-23 | Low | The dashboard shows `cancelled` and `pending_review` as active. | `page.tsx:163` | Filter on `status in ('active','pending_review')` with a separate badge. |
| F-24 | Low | `location_update` socket handler: `dict(cursor.fetchone())` crashes on unknown IDs, and lat/lng of `0` fail the truthiness check. | `app.py:139,152` | Use `is not None` checks and a 404 path. |

### 5.3 Reliability and concurrency

| ID | Sev | Finding | Fix |
|---|---|---|---|
| F-25 | High | **Gevent is unpatched (inference).** Flask-SocketIO auto-selects gevent when installed. Without `monkey.patch_all()`, blocking `sqlite3` (busy_timeout 30s) and `requests` (5s Nominatim) calls stall the single event loop, which freezes every socket. Verification runs in real OS threads alongside the gevent hub. | At the top of `app.py`, before other imports: `from gevent import monkey; monkey.patch_all()`. Set `SocketIO(async_mode='gevent')` explicitly. Move geocoding and AI calls to a job queue (R-0.6). Load-test (R-3.4). |
| F-26 | Med | **Thread-per-upload verification.** It has no queue, no retry when Gemini fails (5xx or quota), no back-pressure, and jobs are lost on restart. | A DB-backed `jobs` table plus a worker loop (fits SQLite), or RQ/Huey with Redis. Use exponential retry and a dead-letter state that is visible in the dashboard. |
| F-27 | Med | **Single-process state.** `active_sessions` and `connected_clients` are in memory. Socket.IO has no message queue, so only one backend process is possible. | Stateless JWT plus Redis `message_queue` once there is more than one process. |
| F-28 | Med | **SQLite limits (inference).** WAL allows one writer. With short transactions this is fine for roughly hundreds of writes/s, but the API, the worker (3s polling with `BEGIN IMMEDIATE`) and the verification threads all contend, and the GPS pulse adds N/10 writes/s. | Keep transactions short. Batch GPS writes, or keep last-known location in memory and persist every 30s. Measure before migrating. |
| F-29 | Low | The worker's ad-hoc JSON `metadata` string can produce invalid JSON for names containing quotes. | Use `json.dumps(...)` (`ai_dispatch_worker.py:312`). |

### 5.4 Tests, ops and tooling

| ID | Sev | Finding | Fix |
|---|---|---|---|
| F-30 | High | **Zero tests** for the backend, dashboard and PWA. Only `resqnet-module2/tests` has 13 unit tests (models, solvers, fairness). A `.coverage` file is committed but no report. | See R-0.4. |
| F-31 | Med | **No CI** and no lint for Python. `typescript.ignoreBuildErrors: true` in both Next apps hides type errors. | See R-0.5. |
| F-32 | Med | **Broken install paths.** `requirements.txt` is stale (missing twilio, google-genai, requests, elevenlabs). `pyproject` requires Python >=3.13 but the brief says 3.11+. `start_simulation_server.bat` uses `D:\Codeathon` paths. The Pi gateway hard-codes an ngrok URL. Both frontends carry `package-lock.json` and `pnpm-lock.yaml`. | Delete `requirements.txt` (use `uv`). Fix the paths to be relative. Make URLs env-driven. Keep one lockfile. |
| F-33 | Med | **No deployment story.** One Dockerfile (backend only, runs dev server). No compose. No HTTPS. No backups of the `.db` files or `uploads/`. No structured logging or metrics. | See R-3.5. |
| F-34 | Low | The repo has no commits. `java backend/crisis_management.db` and `.gradle/` would be committed by the root `.gitignore`. | Extend the root `.gitignore`: `*.db`, `.gradle/`, `.coverage`, `uploads/`, `**/cache/`. |

### 5.5 Privacy

- **Location, photos and phone numbers are stored indefinitely.** There is no retention policy (`incidents.reporter_phone`, `attachments`, `personnel.lat/lng`, `communications`).
- **Victim photos and descriptions go to the Gemini API.** Under some Gemini API tiers, inputs may be used to improve Google's products **(verify against your plan's terms)**. ElevenLabs receives the dispatcher text.
- **Action:** add a `docs/PRIVACY.md` data map. Add retention jobs, for example purging phone numbers 30 days after resolution and blurring or deleting photos after N days unless flagged for evidence. Add consent text in the citizen report flow. Mask phone numbers in timeline text (`sms.py:125` writes the full number into the timeline).

### 5.6 Licensing (commercial potential)

| Asset | Known terms | Action |
|---|---|---|
| `google/siglip-base-patch16-224` | Released under Apache-2.0 on Hugging Face (to my knowledge; re-check the model card). | Keep the NOTICE file. Fine-tuned weights are yours. |
| DisasterVQA (training data for ResQNetMatcher) | **Unknown from the repo.** Many disaster VQA and imagery sets (e.g., built on FloodNet, RescueNet, CrisisMMD) are research or non-commercial, or carry source-image licences. | **Open question Q-4.** Confirm the licence before any commercial claim. A model trained on NC data may inherit restrictions depending on the terms. |
| OSM / Nominatim / Overpass data (`backend/cache/*.json`) | ODbL. Attribution required. The Nominatim public API forbids heavy use. | Add attribution in the map UIs. Self-host for production. |
| OSRM demo server (leaflet-routing-machine default) | Demo only, not for production. | Self-host OSRM or Valhalla with an India extract. This also enables offline routing on a local box. |
| Gemini / ElevenLabs / Twilio | Commercial API terms. | Pin model versions. Budget for them. Document data flows. |

---

## 6. Prioritized roadmap

Effort: **S** ≤ 1 day · **M** 2–5 days · **L** 1–3 weeks. Items are ordered by impact on a working, demo-able, trustworthy system.

### Phase 0: Stabilize (security, config, tests, CI)

**R-0.1 Secret hygiene and first commit** · S · Risk: low
- **What:** rotate the leaked Gemini key (F-01), make all keys env-only, and make a clean first commit.
- **How:**
  - Edit `java backend/.../application.properties` to use `${GEMINI_API_KEY}`.
  - Extend the root `.gitignore` (F-34).
  - Add `backend/.env.example` and `*/.env.local.example` with names only.
  - Run `gitleaks detect` and then commit.
- **Done when:** `gitleaks` is clean, the key is rotated, and every service starts from `.env.example`-documented variables.

**R-0.2 Real authentication** · M · Depends on: R-0.1 · Risk: medium (touches every client call)
- **What:** fix F-02 and F-03.
- **How:**
  - Add `backend/auth/security.py` with `hash_password`, `issue_tokens`, and `decode_token` (PyJWT, HS256, `SECRET_KEY`).
  - Add `backend/auth/decorators.py` with `@require_auth(roles=...)`, which sets `g.user`.
  - Rewrite `routes/auth.py::login` to use `check_password_hash`, and add `/auth/refresh`.
  - Socket.IO: authenticate in `handle_connect(auth)` and store `user_id`/`role` in the session. Reject events whose `personnel_id` is not the caller's own, unless the caller is a dispatcher.
  - Frontends: inject the header in `lib/api.ts::fetchAPI` and `uploadFile`, and pass `auth:{token}` in `hooks/use-websocket.ts`.
- **Done when:** every non-public endpoint returns 401 without a token. A pytest matrix (R-0.4) proves it for each route.

**R-0.3 RBAC + dashboard login** · M · Depends on: R-0.2
- **How:**
  - Add a migration that extends the role CHECK to `citizen|responder|dispatcher|admin` and maps the existing `user1-3` to `dispatcher`.
  - Add `crisis-command-dashboard/app/login/page.tsx` and route guards.
  - Role map: dispatcher only for assign, resolve-confirm, broadcast, geofence CRUD, resources CRUD, register-responder and IoT config. Citizen only for create incident, upload to own incident, and nearby reads.
- **Done when:** a citizen token can't hit dispatcher routes (tested), and the dashboard is unusable without a dispatcher login.

**R-0.4 Backend test harness** · M · Risk: low
- **How:**
  - Create `backend/tests/` with pytest, a temp-file SQLite fixture (point `Config.DATABASE_PATH` at `tmp_path`), the Flask test client, and `socketio.test_client`.
  - Mock `ai_handler.verify_incident_photo` and Nominatim.
  - First suites:
    - `test_ingest_dedup.py`: 500m boundary, type mismatch, 24h window, severity escalation, concurrent double-submit with two threads.
    - `test_lifecycle.py`: create → assign → pending_review → resolve, units released.
    - `test_sms.py`: parse cases, geocode failure, signature rejected.
    - `test_mesh.py`: idempotent `msg_id`, bad types return 400.
    - `test_auth.py`.
- **Done when:** `uv run pytest` passes and covers ≥ 60% of `routes/` and `utils/`.

**R-0.5 CI** · S · Depends on: R-0.4
- **How:**
  - Add `.github/workflows/ci.yml` with jobs for:
    - backend: uv, ruff, pytest
    - resqnet-module2: pytest
    - each Next app: `npm ci`, `next lint`, `tsc --noEmit`, `next build`
  - Remove `ignoreBuildErrors` from both `next.config.mjs` and fix the surfaced errors.
- **Done when:** CI is green on main and blocks merges.

**R-0.6 Config, logging and runtime hardening** · S
- **How:**
  - Make `config.py` read `CORS_ORIGINS`, `DATABASE_PATH`, `UPLOAD_FOLDER` and `FLASK_DEBUG` from env.
  - Add `gevent.monkey.patch_all()` plus explicit `async_mode` (F-25).
  - Use `logging.basicConfig` with JSON format and replace `print`.
  - Add Flask-Limiter on public ingestion routes.
  - Add Twilio signature validation (F-05).
  - Restrict and validate uploads: check magic bytes with Pillow `Image.verify()`, limit to jpg/png/webp/mp4, strip EXIF, and use UUID names (F-06).
- **Done when:** the F-05, F-06, F-09, F-10 and F-25 tests pass, and the logs are structured.

### Phase 1: Core MVP completeness

**R-1.1 Single ingestion service** · M · Depends on: R-0.4
- **What:** one code path for web, SMS, mesh, voice and IoT. This fixes F-13, F-14, F-15 and F-18.
- **How:**
  - Write `backend/services/ingest.py::ingest_report(source, reporter, type, severity, lat, lng, text, external_id)`.
  - It runs `BEGIN IMMEDIATE`, then a bounding-box plus Haversine dedup, then escalation, then the insert/merge, then a timeline row, then **emit `incident_created` or `incident_merged`**.
  - Add the `report_events` table (one row per raw report, with `source`, `external_id` UNIQUE, and `incident_id`). This gives idempotency for SMS (`MessageSid`) and mesh (`msg_id`).
  - Normalise timestamps to UTC with `Z`.
- **Done when:** all five routes call it, dedup tests pass under concurrency, and the dashboard shows new incidents within 1s.

**R-1.2 Trust state and dispatch gating** · M · Depends on: R-1.1
- **How:**
  - Add columns `incidents.trust_state` (`pending`, `trusted`, `unverified`, `suspected_fraud`, `dispatcher_confirmed`) and a `verifications` table (F-16).
  - Policy module `backend/services/trust.py`:
    - multiple independent reports or a dispatcher confirm → `trusted`
    - matcher/Gemini match ≥ threshold → `trusted`
    - fraud flag → `suspected_fraud`, which holds the incident for human review
    - no photo → `pending` (still dispatchable for P0/critical, by explicit policy)
  - The worker query filters by trust (F-07).
  - The dashboard shows a review queue.
- **Done when:** a fraud-flagged incident is never auto-dispatched (tested), and dispatchers can override with a timeline entry.

**R-1.3 Real-time bridge for the worker** · S/M
- **How:** run Redis in compose and use `SocketIO(message_queue=REDIS_URL)` in both `app.py` and the worker (`SocketIO(message_queue=...)` as an emitter-only instance). Emit `personnel_assigned` and `incident_updated` after the commit in `dispatch_matches`. If you want to avoid Redis for the demo, add an `/internal/emit` endpoint protected by a shared secret.
- **Done when:** an AI assignment appears on the dashboard and the responder PWA within 1s with no manual refresh.

**R-1.4 Assignment lifecycle fix** · M
- **How:**
  - Add an `assignments(id, incident_id, personnel_id, state[dispatched|accepted|en_route|on_scene|completed|declined], timestamps)` table.
  - The PWA "Complete" button completes the assignment and submits the incident for review (F-11).
  - Add accept/decline from the PWA.
  - Make the worker respect `declined` (no re-offer for N minutes).
  - Use one status enum shared with TS (F-20).
- **Done when:** no re-dispatch loop occurs (tested), and timeline shows per-unit timings, which also feed response-time analytics.

**R-1.5 Incident-scoped chat** · S
- **How:** add a per-incident tab in `comms-view.tsx` and `communications-panel.tsx` that uses `join_incident` and `new_message`, listens for `message_received`, and authorises room joins by assignment or role.
- **Done when:** messages are visible only to the dispatcher and the units assigned to that incident.

**R-1.6 Offline-capable PWA** · M
- **How:**
  - Replace `public/sw.js` with Workbox (e.g. `@serwist/next`) to get a versioned precache and network-first for HTML.
  - Add an IndexedDB outbox for reports, photos, status changes and GPS points, flushed by Background Sync or on `online`. The server dedups by a client-generated `external_id`.
  - Cache map tiles for the assigned incident's area.
  - Add a fallback to straight-line distance and bearing when OSRM is unreachable.
- **Done when:** a report made in airplane mode is delivered exactly once on reconnect (tested with a Playwright offline test).

**R-1.7 GPS over Socket.IO** · S
- **How:** in `use-responder-location.tsx`, emit `location_update` (authenticated) with REST as fallback. The server throttles DB writes (F-28).
- **Done when:** the dashboard marker latency is under 1s and DB writes are at most 1 per 30s per unit.

**R-1.8 SMS and voice completeness** · S/M
- SMS:
  - Add a reply flow for a missing location.
  - Expand the keyword list (Hindi/Marathi transliterations: *aag*, *baadh*, *bhukamp*).
  - Add reference lookup (`STATUS <id>`).
- Voice: create the incident at the end of the conversation (F-21).
- **Done when:** both create incidents through `ingest_report` with tests.

**R-1.9 Geofencing and heatmap (only if they stay in the pitch)** · M
- **How:**
  - Add a dashboard tool to draw a circle zone on the map, which calls `alertsAPI.createGeofenceZone`.
  - Check geofences on the server for every location update and emit `geofence_alert` to that user and to dispatch.
  - Add a heatmap with `leaflet.heat` or a deck.gl `HeatmapLayer` from `/api/analytics/incidents`.
- Otherwise, remove these claims from the README and landing page.
- **Done when:** the claims match the code.

### Phase 2: AI hardening

**R-2.1 Bring ResQNetMatcher into the repo** · M · Risk: low
- **What:** make the model reproducible and owned.
- **How:**
  - Create `ml/matcher/` with:
    - `data.py` (`make_claim_pair`, cross-image negatives, generic-claim filter, image-level 70/15/15 split with fixed seed and split manifests saved as CSV of image IDs),
    - `model.py` (SigLIP + head),
    - `train.py` (config via YAML),
    - `eval.py`,
    - the notebook under `ml/notebooks/`.
  - Store checkpoints outside git (a Hugging Face private repo or Git LFS) with a `model_card.md`: data, licence, metrics, intended use, and known failure modes.
- **Done when:** `python -m ml.matcher.eval --ckpt v2` reproduces F1 ≈ 0.715 and AUC ≈ 0.844 on the saved test split.

**R-2.2 Precision-oriented threshold calibration** · S · Depends on: R-2.1
- **What:** the current model over-predicts "match". For fraud use, the operating point matters more than F1.
- **How:**
  1. Temperature-scale the logits on val and report ECE before and after.
  2. Plot the PR curve on val.
  3. Choose the threshold `τ` maximising precision subject to recall ≥ R_min (e.g. 0.6), or maximising F0.5.
  4. Freeze `τ` in `ml/matcher/thresholds.json` (versioned), and report test metrics only at that frozen `τ`.
  5. Use a three-way decision instead of binary: `match` (p ≥ τ_hi), `mismatch` (p ≤ τ_lo), and `abstain`, which routes to Gemini or a human.
- **Done when:** test precision on class 1 is at or above an agreed target (Q-5) at the documented recall, with calibration plots committed.

**R-2.3 Error analysis** · S/M
- **How:**
  - Slice test errors by negative type (same-image contradiction vs cross-image), disaster category, claim template or question type, claim length, and image source.
  - Check for leakage: near-duplicate images across splits (pHash), and generic claims that slipped past the filter.
  - Build a 200–500-pair **in-domain** eval set by writing ResQNet-style claims ("Building fire, 3rd floor, smoke visible") for real disaster images. DisasterVQA question-derived claims differ in style from citizen reports.
- **Done when:** an error-analysis report lists the top 3 failure modes, with an action for each.

**R-2.4 Partial unfreezing** · M · Depends on: R-2.2, R-2.3
- **How:**
  - Unfreeze the last 1–2 vision and text encoder blocks with LR around 1e-6 to 5e-6 (head at 1e-4), using layer-wise LR decay and weight decay of 0.01.
  - Early-stop on **val AUPRC**, not F1.
  - Keep the loss weighting and add hard-negative mining from the cross-image pool.
  - Compare against frozen v2 over 3 seeds and report mean ± std.
- **Done when:** a statistically meaningful AUPRC gain on the in-domain set, or the documented decision to stay frozen.

**R-2.5 Production inference service** · M · Depends on: R-2.1
- **How:**
  - Add `backend/ai/matcher.py` (in-process) or `services/matcher/` (FastAPI) exposing `score(image_path, claims[]) -> probs`.
  - Make claims from `(type, description)` via templates.
  - Cache text embeddings for template claims.
  - Use CPU inference via ONNX Runtime with dynamic INT8 quantisation, and benchmark latency at p50 and p95. My estimate for SigLIP-base on a laptop CPU is a few hundred ms per image **(inference, measure it)**.
  - Batch jobs from the R-0.6 queue.
  - Record `model_version`, `threshold_version` and `latency_ms` in `verifications`.
- **Done when:** p95 is under 1s on the demo machine and the service has a health endpoint and a version endpoint.

**R-2.6 Shadow mode and safe Gemini replacement** · M · Depends on: R-1.2, R-2.5
- **How:**
  - For every photo, run both the matcher and Gemini and store both in `verifications`. Only one drives `trust_state`, chosen by a config flag.
  - Build a dashboard "AI audit" view showing agreement rate, disagreements and dispatcher overrides.
  - Fallback chain: matcher, then Gemini if the matcher abstains or errors, then human.
  - Switch when, on at least N = 200 real or simulated reports, matcher precision is at or above Gemini's precision with dispatcher decisions as ground truth.
- **Done when:** a written switch-over decision backed by shadow data, and Gemini is reduced to fallback with a pinned model version.

**R-2.7 IRD (Image Recapture Detection)** · L
- **How:**
  - Data:
    - Capture about 300 of your own photos.
    - Real recaptures: show them on 3–4 screen types (phone OLED, laptop LCD, monitor) and re-photograph at varied distance and angle. This forms the **real test set only**.
    - Synthetic training data: generate moiré by resampling the image through a simulated RGB subpixel grid, rotating and scaling it, re-sampling at the camera sensor's Bayer grid, then adding gamma, blur, perspective warp and JPEG re-compression.
  - Model: a MobileNetV3 or EfficientNet-B0 on full-res patches, plus an FFT/high-pass residual branch.
  - Cheap auxiliary signals: EXIF presence and timestamp vs report time, screen-bezel or edge detection, pHash lookup against previously submitted images (catches straight re-uploads).
  - Integration: add an `ird_score` column to `verifications` and feed it into the trust policy.
- **Done when:** AUC ≥ 0.9 on the *real* recapture test set and a documented synthetic-to-real gap.

**R-2.8 Disaster classification and severity ranking in-house** · M/L
- **How:**
  - Step 1: zero-shot classification with the fine-tuned SigLIP text tower over a fixed label set (`fire, flood, collapse, accident, medical, other`) to get a baseline with no training.
  - Step 2: train a linear probe on a labelled disaster dataset (check its licence) plus your own data.
  - Severity: an ordinal head (CORAL/CORN loss) fused with text features (keywords, victims count) and `report_count`. Output a *suggestion* for the dispatcher, never an override.
  - Keep Gemini as the fallback behind the same interface.
- **Done when:** macro-F1 is reported on in-domain data, and the dashboard shows the suggestion with an accept button.

### Phase 3: Resilience and scale

**R-3.1 Mesh gateway contract** · M · Do this first; it unblocks Android work.
- **How:**
  - Add `POST /api/mesh/sync` that accepts batches: `{gateway_id, sent_at, bundles:[{msg_id, priority P0|P1|P2, origin_ts, lat, lng, type, hop_count, ttl, payload_hash, sig}]}`.
  - Authenticate with per-device Ed25519 keys registered by a dispatcher. Use HMAC as an interim step.
  - Upsert idempotently through `report_events`.
  - Return per-bundle ACKs (`stored`, `merged`, `duplicate`, `rejected`) for MultiTierAck propagation.
  - Keep `/api/sosmesh` as a compatibility shim.
  - Add a `mesh_bundles` table (it can live in SQLite).
- **Done when:** an OpenAPI spec exists and contract tests pass. A Python gateway simulator in `scripts/mesh_gateway_sim.py` can push 1k bundles idempotently.

**R-3.2 Android SOS Mesh app (build from scratch)** · L (multi-sprint) · Depends on: R-3.1 · Risk: high (BLE and WiFi Direct fragmentation, background limits)
- **Suggested build order with a definition of done for each step:**
  1. **BundleStore** (Room) and **OfferHash** (Bloom filter or truncated-hash summary). DoD: two phones exchange their sets.
  2. **BLE advertise and scan** of compact P0 SOS, using extended advertising plus a GATT fallback. DoD: 3-hop relay in a hallway test.
  3. **GossipEngine** with priority-based forward probability and TTL, plus **AdaptiveFlooding**. DoD: delivery ratio is measured.
  4. **GatewaySync** to R-3.1 on regained connectivity. DoD: end-to-end into the dashboard.
  5. **MultiTierAck** (gateway ACK flooding back, clearing stores).
  6. **BurstHandoff** over WiFi Direct for photos and bulk bundles, plus **GroupOwnerPriority**.
  7. **RelayPrioritization** and **WakeScheduler** (battery-aware duty cycling via WorkManager and a foreground service).
- Also build a desktop mesh simulator (Python, or ns-3) to tune parameters before field tests.

**R-3.3 DB decision and migration path** · M
- **Recommendation:** do **not** migrate for the final-year demo. SQLite WAL with short transactions and a single writer process is adequate (measure it in R-3.4). Do this now instead:
  - Move SQL into `backend/repositories/*.py` with SQLAlchemy Core.
  - Add Alembic migrations, replacing `init_db()`'s `CREATE IF NOT EXISTS`.
  - Use bounding-box prefilters plus composite indexes.
- **Migrate to PostgreSQL + PostGIS (`ST_DWithin` on `geography`) when any of these is true:**
  - you need more than one API process or host,
  - sustained writes exceed what R-3.4 shows SQLite can handle,
  - you need concurrent worker and API writes without lock retries.
- **Done when:** the schema is under Alembic, the app runs on either engine via `DATABASE_URL`, and the test suite runs against both in CI.

**R-3.4 Load and chaos testing** · M · Depends on: R-0.6, R-1.3
- **How:**
  - Use Locust for ingestion (100 reports/s burst and a duplicate storm) and a python-socketio client swarm (500 responders × 10s GPS).
  - Record p95 latency, `database is locked` rate and socket fan-out latency.
  - Chaos: kill the worker, kill Gemini (simulated by timeouts) and drop network to the PWA.
- **Done when:** a results doc gives the capacity numbers that justify the R-3.3 decision.

**R-3.5 Deployment** · M
- **How:**
  - Write `docker-compose.yml` with backend (gunicorn with a gevent-websocket worker, 1 process unless Redis is present), worker, redis, the matcher service, both Next apps (`output: 'standalone'`), and Caddy for TLS.
  - Add a named volume for DBs and uploads, with a nightly `sqlite3 .backup` to off-box storage.
  - Add a `/health` that actually checks the DB (currently a hard-coded `'connected'`, `app.py:73-75`).
  - Add Sentry or OpenTelemetry for errors.
- **Done when:** `docker compose up` brings up the full demo on a fresh machine.

**R-3.6 Fix the allocator's production gaps** · M
- **How:**
  - Fix F-08 and F-19.
  - Derive the MCFP region grid from the data extent (or config) instead of the Mumbai bbox (`ai_dispatch_worker.py:95-96`).
  - Replace the placeholder `BENCHMARK_RESULTS.md` with real runs of `scripts/benchmark_allocation.py`.
  - Make fairness operate over the batch, not per pair.
- **Done when:** the scorer status is logged and is ENABLED, and real benchmark numbers are committed.

### Phase 4: Research and productization

**R-4.1 Evaluation protocol** · M
- **Matcher and IRD:** frozen splits plus an in-domain set. Report AUPRC, precision at fixed recall, ECE, and bootstrap 95% CIs, with 3 seeds.
- **Dispatch:** use the existing `resqnet/evaluation/` (`baselines.py`, `statistical_tests.py`). Compare greedy, Hungarian, Hungarian + MCFP and Hungarian + neural on identical seeded scenarios. Metrics: mean and p90 response time, unmet demand, and Gini across districts. Use paired Wilcoxon tests.
- **Mesh:** delivery ratio, latency and energy per delivered P0, against epidemic and spray-and-wait baselines in simulation.

**R-4.2 Ablations** · M
- **Matcher:** frozen vs partial unfreeze, without cross-image negatives, without same-image contradictions, without the generic-claim filter, and temperature scaling on vs off.
- **IRD:** synthetic-only vs synthetic plus a few real samples, and with or without the FFT branch.
- **Dispatch:** with or without MCFP guidance, with or without the fairness term.

**R-4.3 Contribution framing (pick one primary)** · S
- **(a) Trust-aware crisis ingestion.** Claim–image consistency, recapture detection and multi-source corroboration combined into a calibrated trust state that gates automated dispatch. Novelty: the precision-first operating point plus abstention, evaluated on an in-domain benchmark that you release (if licences allow).
- **(b) Priority-aware DTN gossip** for SOS under battery constraints with gateway ACKs.
- **(c) Hierarchical fair dispatch.** This is weaker today because nothing is learned online.
- **Recommendation: (a).** It has the most of your own work (ResQNetMatcher, IRD), is measurable, and directly tied to system safety.

---

## 7. Quick wins (each under a day)

1. Rotate the Gemini key and move it to env (F-01). Fix the root `.gitignore` (F-34).
2. `domain="mixed"` in `ai_dispatch_worker.py:78` (F-08), after confirming that `scenarios.py` "mixed" covers the live case.
3. Worker: add `AND i.is_verified != -1` to the dispatchable query (`ai_dispatch_worker.py:154`). This is a stop-gap for F-07 until R-1.2.
4. Emit `incident_created` in `incidents.py` create, `sos_mesh.py` and `iot.py`. Subscribe to it in the dashboard at `page.tsx:322` (part of F-12).
5. URL-encode the Nominatim query via `params=` and stop defaulting to Delhi (F-14).
6. Twilio `RequestValidator` on `/sms/webhook` (F-05).
7. `werkzeug.security` password hashing plus rehash of the seeds (F-03).
8. Remove `/api/auth/users` or guard it, and drop `reporter_phone` from public incident lists (F-06).
9. Replace `with get_db_connection()` by `closing(...)` (F-17). Use `json.dumps` for worker metadata (F-29).
10. Store `severity_estimate` from Gemini as `ai_severity_suggestion` (F-16, partial).
11. Mission "Complete" calls resolve, which sets `pending_review`, instead of only setting status to `available` (F-11).
12. `gevent.monkey.patch_all()` plus explicit `async_mode='gevent'`, and `debug` from env (F-25, F-10).
13. Delete the duplicate `/personnel/user/<id>` route and the stale `requirements.txt`. Fix the `D:\Codeathon` paths (F-22, F-32).
14. Bump the SW cache to network-first for navigations so deployments propagate (§3.2 Offline).
15. Update README and `docs/ARCHITECTURE.md` §6 to reflect reality, using §4 of this report.

---

## 8. Open questions

1. **Q-1 Android mesh app:** does it exist in another repo? If yes, link it and I'll map it against §3.3. If not, confirm it is in scope for the final-year deliverable or should be presented as design-only.
2. **Q-2 Java backend:** is `java backend/` abandoned? Can it be deleted or archived?
3. **Q-3 ResQNetMatcher artefacts:** where do the notebook, `resqnet_matcher_v2_best.pt` (and v3), and the split manifests live? Can they be added to `ml/` (with weights via LFS or HF)?
4. **Q-4 DisasterVQA licence:** what are the exact terms, including the source-image licences? This decides whether the matcher can be used commercially.
5. **Q-5 Precision target:** what precision and recall floor is acceptable for "match", for example "≥ 0.85 precision at ≥ 0.5 recall"? What should happen to abstentions (Gemini or human)?
6. **Q-6 Dispatch policy for unverified reports:** should a no-photo P0 or critical report auto-dispatch immediately (life-safety first), or wait for corroboration?
7. **Q-7 Target geography:** Delhi (SMS, IoT and seed defaults) or Mumbai (worker grid, sim)? This affects geocoder bias, MCFP grid and OSRM extracts.
8. **Q-8 Design docs:** `ResQNet_System_Architecture.puml`, `ResQNet_AI_Pipeline.bpmn` and the SOS Mesh design doc are not in the repo. Should they be added to `docs/`?
9. **Q-9 Dispatcher vs `user` role:** are seeded `user1-3` dispatchers, and are citizens meant to self-register?
10. **Q-10 Deployment target:** a single laptop for the demo, a campus server, or cloud? This sets the R-3.3 and R-3.5 scope.
11. **Q-11 Gemini plan tier:** is a paid or no-training tier in use? This is relevant to the privacy of victim photos.

---

## 9. Appendix

### 9.1 REST API (Flask, prefix `/api`; **auth: none on every route today**)

| Method & path | Purpose | Notable payload / behaviour |
|---|---|---|
| POST `/auth/login` | Login | `{username,password}` → `{token,user}` (in-memory token) |
| POST `/auth/logout`, GET `/auth/me` | Session | Bearer token checked here only |
| GET `/auth/users?role=` | List users | Exposes email and phone |
| POST `/auth/register-responder` | Create user + personnel | `{username,password,name,personnel_role,email?,phone?}` |
| GET `/incidents?status&severity&type` | List, with responders/resources/attachments | N+1 queries |
| GET `/incidents/:id` | Detail + timeline + attachments + comms | |
| POST `/incidents` | Create or merge (500m/24h/same type) | `{title,type,severity,lat,lng,description?,location_name?,report_source?}` |
| PUT `/incidents/:id` | Update whitelisted fields | |
| POST `/incidents/:id/assign` | Assign `{personnel_ids[],resource_ids[]}` | No availability check |
| POST `/incidents/:id/upload` | Multipart `file` | Starts the Gemini thread for images |
| GET/POST `/incidents/:id/timeline` | Timeline | |
| POST `/incidents/:id/resolve` | `{confirm?,action:'resolve'\|'cancel',reason?}` | `pending_review` unless `confirm` or cancel |
| GET `/attachments?limit`, GET `/incidents/:id/attachments` | Evidence | |
| GET `/personnel`, `/personnel/available`, `/personnel/:id`, `/personnel/user/:uid` | Read | |
| POST `/personnel` | Create | |
| PUT `/personnel/:id/location` | `{lat,lng}` | Emits `personnel_location_updated` |
| PUT `/personnel/:id/status` | `{status}` | `available` clears the assignment |
| POST `/personnel/:id/assign` | Self-assign `{incident_id}` | Emits `personnel_status_updated`, `personnel_assigned` |
| GET/POST `/resources`, PUT `/resources/:id`, GET `/resources/public` | Resources | |
| GET `/alerts/nearby?lat&lng&radius`, POST `/alerts` | Alerts | |
| GET/POST `/alerts/geofence`, PUT `/alerts/geofence/:id`, POST `/alerts/geofence/check` | Geofences | |
| GET `/comms/incident/:id`, POST `/comms`, PUT `/comms/:id/read`, GET `/comms/unread`, GET `/comms/broadcast` | Messages | |
| GET `/analytics/dashboard`, `/analytics/incidents`, `/analytics/personnel`, `/analytics/resources`, `/analytics/response-time/:id` | Analytics | |
| GET `/notifications`, PUT `/notifications/:id/read`, POST `/notifications/broadcast` | Notifications (DB rows only) | |
| POST `/sms/webhook` | Twilio form `Body`, `From` → TwiML | Emits `incident_created` |
| POST `/sosmesh` | `{msg_id,name,latitude,longitude,emergency,timestamp,delivered?}` | Create or merge |
| GET `/sosmesh/messages`, `/sosmesh/messages/:msg_id` | Read mesh messages | Full scan |
| POST `/iot/stream` | Sensor JSON (`system_id`, temperature, accel_x/y/z, gas_voltage\|ppm, water_level, rain_level…) | Emits `iot_data_stream` |
| GET/POST `/iot/configs`, GET `/iot/logs/:system_id` | IoT config and logs | |
| POST `/voice-bot/chat` | `{text,history[]}` → `{text,audio(base64 mp3),history}` | No incident created |
| GET `/` , `/health`, `/uploads/<path>` (no prefix) | Info, static health, public files | |

**Simulation server (:8000):** `GET /api/simulate/precompute`, `WS /ws/simulate` (`resqnet-visualizer/backend/app/main.py`).

### 9.2 Socket.IO events (`backend/app.py`)

| Event | Direction | Payload | Emitted by | Consumed by |
|---|---|---|---|---|
| `connection_established` | S→C | `{message,sid}` | connect | — |
| `join_incident` / `leave_incident` | C→S | `{incident_id}` | dashboard hook | server → `joined_incident`/`left_incident` |
| `location_update` | C→S | `{personnel_id,lat,lng}` | **none** (hook exists) | server |
| `personnel_location_updated` | S→C | `{personnel_id,name,location,status}` | REST location / socket | dashboard |
| `status_update` | C→S | `{personnel_id,status}` | none found | server |
| `personnel_status_updated` | S→C | `{personnel_id,name,status,assigned_incident_id,…}` | REST status / assign / resolve | dashboard, PWA |
| `personnel_assigned` | S→C | `{personnel_id,incident_id}` | REST self-assign | dashboard, PWA |
| `incident_update` | C→S | `{incident_id,type,data}` | none found | server → `incident_updated` |
| `incident_updated` | S→C | varies | resolve, socket | dashboard, PWA |
| `incident_resolved` | S→C | `{incident_id,status,…}` | resolve | dashboard, PWA |
| `incident_created` | S→C | `{id,title,type,severity,location,…}` | **SMS only** | PWA only |
| `new_message` | C→S | `{incident_id,message,sender_name}` | **none** | server → `message_received` (room) |
| `message_received` | S→C | | server | **nobody** |
| `broadcast_message` | C→S | `{message,sender_name,sender_id}` | dashboard, PWA | server → `broadcast_received` |
| `broadcast_received` | S→C | | server | dashboard, PWA |
| `communication_received` | S→C | system notice on resolve | resolve | — |
| `geofence_breach` | C→S | `{zone_id,personnel_id,location}` | none found | server → `geofence_alert` (all) |
| `iot_data_stream` | S→C | sensor values + alerts | `/iot/stream` | dashboard IoT tab |

### 9.3 Database schema (`backend/database.py`, `backend/iot_database.py`; no migrations)

- **users:** id, username UNIQUE, password (plaintext), name, role CHECK(`user`,`responder`), email, phone, avatar, status, created_at, last_login
- **incidents:** id, title, description, type, severity, status (`active`/`pending_review`/`resolved`/`cancelled` in use), lat, lng, location_name, report_source, reported_by, reporter_phone, victims_count, report_count, sosmesh_messages (JSON text), is_verified (1/0/−1), verification_score, ai_analysis, system_id_source, created_at, updated_at, resolved_at
- **personnel:** id, user_id→users, name, role, status, lat, lng, assigned_incident_id→incidents, created_at, updated_at
- **resources:** id, name, type, status, lat, lng, is_public, assigned_incident_id, created_at, updated_at
- **communications:** id, incident_id (NULL = broadcast), sender_id, sender_name, message, type, read_status, created_at
- **alerts:** id, incident_id, lat, lng, radius, message, severity, created_at, expires_at
- **incident_timeline:** id, incident_id, event_type, description, user_id, user_name, metadata, created_at
- **attachments:** id, incident_id, filename, filepath, file_type, file_size, uploaded_by, created_at
- **geofence_zones:** id, incident_id, name, lat, lng, radius, zone_type, active, created_at
- **notifications:** id, user_id (NULL = all), incident_id, title, message, type, priority, read_status, created_at
- **iot_configs / iot_logs:** duplicated in both DBs. Only `iot_sensors.db` is used by routes.
- **No indexes beyond PKs and UNIQUE.** Add `(status,type,created_at)` on incidents, `(assigned_incident_id)` on personnel and resources, and `(incident_id,created_at)` on the timeline.

### 9.4 Environment variables (names only)

| Component | Variables |
|---|---|
| backend | `SECRET_KEY`, `GEMINI_API_KEY` (or `GOOGLE_API_KEY`), `ELEVENLABS_API_KEY`, `RESQNET_MAX_ROUNDS`, `RESQNET_MULTI_SLOT`. *Needed but not yet read:* `TWILIO_AUTH_TOKEN`, `CORS_ORIGINS`, `DATABASE_URL`, `REDIS_URL`, `FLASK_DEBUG` |
| dashboard | `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_SOCKET_URL`, `NEXT_PUBLIC_SIMULATION_WS_URL` |
| PWA | `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_SOCKET_URL` |
| java backend | `gemini.api.key` property (currently hard-coded; must become env) |
| scripts | none (URLs hard-coded in `scripts/raspberry_pi_gateway.py`) |

### 9.5 Running each component (as the code stands)

```bash
# Backend API (Python 3.13; uses pyproject/uv.lock, NOT requirements.txt)
cd backend && uv sync && uv run python app.py            # http://localhost:5000 ; creates crisis_management.db + seeds users

# AI dispatch worker (needs torch, torch_geometric, scipy from resqnet-module2)
cd resqnet-module2 && uv venv && uv pip install -e ".[test]"
cd ../backend && ../resqnet-module2/.venv/Scripts/python ai_dispatch_worker.py   # Windows path; use bin/python elsewhere

# Allocator tests
cd resqnet-module2 && .venv/Scripts/python -m pytest

# Simulation WS server (Mumbai OSMnx graph)
cd resqnet-visualizer/backend && ../../resqnet-module2/.venv/Scripts/python run_server.py   # ws://127.0.0.1:8000/ws/simulate

# Command dashboard
cd crisis-command-dashboard && npm install && npm run dev                 # http://localhost:3000

# Responder / citizen PWA
cd field-responder-ui && npm install && npm run dev -- -p 3001            # http://localhost:3001

# IoT simulator
python scripts/simulate_iot_v2.py                                          # posts to localhost:5000/api/iot/stream

# Docker (backend only; runs the dev server)
docker build -t resqnet-backend backend && docker run -p 5000:5000 --env-file backend/.env resqnet-backend
```
