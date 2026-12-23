# ResQNet: implementation report

*2026-12-04. Covers every task in `ResQNet_Implementation_Plan.md` (2026-12-03). IDs (R-x.x, F-xx,
Q-x) match the plan and `docs/NEXT_STEPS_REPORT.md`.*

## Summary

The prototype is now access-controlled, trust-gated and tested. Every report channel (web, SMS,
mesh, voice, IoT) goes through one ingestion service. Nothing fraud-flagged is auto-dispatched. The
re-dispatch loop is gone. New incidents reach the dashboard in about 30 ms. A report made offline is
delivered exactly once.

Measured results:
- **Load:** 116 reports/s at p95 208 ms with zero lock errors, and a 100-unit GPS swarm at a 7 ms
  median ack.
- **Allocator:** a real benchmark replaces the placeholder table.
- **Mesh:** the gossip protocol delivers 100% of SOS messages at a quarter of epidemic flooding's
  transmissions. *(Pending re-run, added at merge: in `sim/mesh/simulator.py` only gossip spreads
  delivery ACKs, and line 144 lets every protocol see which messages were delivered. With ACKs for
  epidemic too, both need about 25 transmissions per delivered P0; without the oracle, gossip needs
  about 73. Re-run with every protocol given the same ACK and duty cycle before citing this.)*

**Not done**, because each needs something only you can provide:
- revoking the leaked Gemini key;
- the matcher notebook, checkpoints and data;
- your own photos for recapture testing;
- an Android SDK and test phones;
- a running Docker daemon;
- the paper writing itself.

Two findings change the project's claims:
1. **The "trained" GNN dispatch scorer was never trained.** The training loop was a mock and its
   metrics were placeholders. Real training now exists, and it fails its own validation gate, so the
   scorer stays off.
2. **The zero-shot SigLIP matcher works but is uncalibrated.** It ranks claims correctly, but its raw
   probabilities are around 1e-4, so it can't be used without calibration on labelled data.

## Verification at hand-off

| Suite | Command | Result |
|---|---|---|
| Backend API, ingest, trust, lifecycle, realtime, channels, migration, retention | `cd backend && uv run pytest` | **196 passed** (+1 skipped: the torch test below); routes + utils coverage 83% |
| Dispatch through the real ResQNet allocator | `../resqnet-module2/.venv/Scripts/python -m pytest tests/test_worker_module2.py` | **3 passed** |
| Allocator (module2, pre-existing) | `cd resqnet-module2 && uv run pytest` | **13 passed** |
| ML: matcher data and calibration, IRD, classification | `cd ml && uv run pytest` | **13 passed** |
| Mesh simulator | `python -m pytest sim/mesh/test_simulator.py` | **4 passed** |
| mesh-core (Kotlin), incl. cross-language signature and hash vectors | `cd sos-mesh-app && ./gradlew :mesh-core:test` | **8 passed** |
| PWA offline e2e (Playwright, real browser + backend) | `bash scripts/run_e2e.sh` | **1 passed** |
| Type checks / builds | `npx tsc --noEmit`, `next build` (both apps) | clean, both build |
| Lint | `ruff check` (backend, ml) | clean |
| Generated TS enums | `scripts/gen_states_ts.py --check` | up to date |
| Compose file | `docker compose config` | valid (images **not** built: no Docker daemon) |

CI (`.github/workflows/ci.yml`) runs all of the above. It has not run on GitHub yet: the repository
has no commits or remote.

## Phase 0: Stabilize

| Item | Status | What was done / evidence |
|---|---|---|
| R-0.1 Secrets | **Partly done; you must act** | Gemini key removed from the Java properties file (never printed); `java backend/` archived to `../FinalYear_Project_archive/java-backend-2026-12-04.zip` (key redacted) and deleted (Q-2 default). Root `.gitignore` extended; `.env.example` for backend and both apps; `.pre-commit-config.yaml` (gitleaks, ruff). A pattern scan found no other keys. **Still needed: revoke the old key in Google AI Studio; install gitleaks/pre-commit; make the first commit.** |
| R-0.2 Authentication | Done | `backend/auth/`: hashed passwords (scrypt), JWT access (15 min) and refresh (7 days, single use, revocable), `require_auth`, `/auth/refresh`. Socket.IO rejects connections without a valid token. Both frontends send bearer tokens, refresh on 401 and reconnect sockets with the new token. Deviation: legacy plaintext passwords are re-hashed during migration instead of on first login. |
| R-0.3 RBAC + dashboard login | Done | Roles citizen, responder, dispatcher, admin; seeded `user1-3` become dispatchers (Q-9); citizen self-registration; dashboard `/login` + `AuthGate` + logout. `test_rbac_matrix.py` asserts every route is guarded or explicitly public, returns 401 without a token, and enforces the matrix (citizen/responder 403 on staff routes, dispatcher 403 on admin routes). |
| R-0.4 Test harness | Done | `backend/tests/` (temp DB per test, Socket.IO test client, per-role tokens, Gemini/Nominatim mocked). 83% coverage on `routes/` + `utils/` (target 60%). |
| R-0.5 CI | Done (not yet run on GitHub) | Jobs: secrets, backend, module2 + worker, ml, mesh-sim, web (both apps), mesh-core, PWA e2e. `ignoreBuildErrors` removed from both Next apps and the surfaced type errors fixed; `pnpm-lock.yaml` deleted (npm only). |
| R-0.6 Hardening | Done | Env-driven config, fail-fast `SECRET_KEY` in production; gevent patched before imports (`app.py` main, `wsgi.py`); JSON logs; Flask-Limiter on login/register/reports/uploads/device endpoints; Twilio `RequestValidator` (fails closed) + `ProxyFix`; uploads checked with `Image.verify()`, type allow-list, UUID names, EXIF/GPS stripped (summary kept); `/auth/users` admin-only; phones stripped for non-staff; `/uploads` via signed, expiring URLs; `debug` off; `/health` queries the DB. |
| Day-1 quick wins | Done | F-01, F-07, F-08, F-17, F-22, F-23, F-24, F-29 all fixed (see the Phase 1 and Phase 3 rows). |

## Phase 1: Core MVP

| Item | Status | What was done / evidence |
|---|---|---|
| R-1.1 Single ingestion | Done | `services/ingest.py` used by web, SMS, mesh, voice and IoT. `BEGIN IMMEDIATE`, `report_events(source, external_id)` idempotency, bbox + Haversine dedup, severity escalation, post-commit events. Tests: 500 m boundary, type mismatch, 24 h window, nearest-candidate merge, 8-thread concurrent submit → 1 incident. UTC `Z` timestamps everywhere plus a migration; composite indexes. SMS: URL-encoded, India-scoped, cached geocoding; no Delhi default. Mesh: pydantic validation, string coordinates accepted. Deviation: an SMS with no locatable place is parked as `needs_location` (the sender is asked for a landmark) rather than creating an incident with NULL coordinates. |
| R-1.2 Trust + gating | Done | `incidents.trust_state/trust_override/dispatchable/ai_severity_suggestion`; `verifications` table (one row per attachment per model); pure `compute_trust`; the worker reads only `dispatchable`; review queue with Confirm/Reject (logged); AI severity stored as a suggestion only. Q-6 default applied: a critical report with no photo is dispatchable. |
| R-1.3 Real-time bridge | Done | `services/realtime.py`: in-process, Redis message queue, or `POST /internal/emit` (shared secret). The worker emits after commit. The dashboard listens for `incident_created/merged`. Live measurement: incident to dashboard socket in **30 ms**. |
| R-1.4 Assignment lifecycle | Done | `assignments` table and state machine, `domain/states.py` + generated `lib/states.ts` (both apps), PWA Accept/Decline, "Complete" completes the assignment, so the incident goes to `pending_review`. Manual assign returns 409 with conflicts. Decline cooldown. Per-unit timings at `/analytics/incidents/<id>/timings`. The no-re-dispatch test passes. |
| R-1.5 Incident chat | Done | Server-authorised incident rooms (dispatch, or an active assignment); Broadcast + Incident tabs in both UIs. Tested with separate socket clients. |
| R-1.6 Offline PWA | Done, with a deviation | Hand-written versioned service worker (not Serwist, which has no Turbopack support): network-first pages, cache-first build assets, capped tile cache, **API never cached** (the old worker cached API responses forever). IndexedDB outbox with `client_id` idempotency, `online` + Background Sync flush, tile prefetch around the assigned incident, straight-line fallback when OSRM is down. **Playwright e2e passes** (offline submit → queued → delivered once). Self-hosted OSRM: compose profile + instructions, not run. |
| R-1.7 GPS over Socket.IO | Done | 10 s pulse over the socket with REST fallback; broadcast immediately, persisted at most every 30 s (tested with a fake clock). |
| R-1.8 SMS + voice | Done | Landmark reply flow, Hindi/Marathi keywords, `STATUS <id>` (reporter only), phone masking. The voice bot's `/voice-bot/finalize` creates a real incident (Gemini extraction + browser GPS); clients are lazy, and a missing key gives 503, not a crash. IoT: registered device key required; nodes are no longer auto-registered at Delhi. |
| R-1.9 Geofencing + heatmap | Done | Dashboard draw tool (click map → name/radius/type), zone list and delete; server-side breach detection on each GPS update (`geofence_alert` to the unit and dispatch; client-reported breaches removed); proximity alerts for nearby critical incidents (capped at 3); deck.gl `HeatmapLayer` from `/analytics/heatmap`. |
| R-1.10 Frontend polish | Mostly done | Critical severity, offline banner, consent text, local-time rendering, cancelled incidents hidden, trust / `pending_review` / AI-suggestion badges, `NavigationCard` removed, OSM attribution, Mumbai map defaults (Q-7). Missing: a one-click "Accept AI severity" button (dispatchers edit severity manually). |

## Phase 2: AI

| Item | Status | What was done / evidence |
|---|---|---|
| R-2.1 Matcher in repo | Code done; artefacts missing | `ml/matcher/{data,model,train,eval,calibrate,inference}.py`, `configs/v2.yaml`, `model_card.md`. **Not in repo: the notebook, v2/v3 checkpoints, data and split manifests (Q-3), so F1 0.715 / AUC 0.844 is not reproduced. DisasterVQA licence unresolved (Q-4).** |
| R-2.2 Calibration | Tooling done | Temperature scaling (golden-section NLL), ECE, PR-based `tau_hi`/`tau_lo` with a precision target and an F0.5 fallback, three-way decision, frozen versioned `thresholds.json`, bootstrap CI. Tested on synthetic overconfident logits (ECE halves; precision target met). Not yet run on real v2 logits. |
| R-2.3 Error analysis | Tooling done | Slices by negative type, disaster type and claim length → `reports/error_analysis.md`. Not done: pHash cross-split leakage check, and the 200-500 pair in-domain set (needs human labelling). |
| R-2.4 Partial unfreezing | Hook only | `unfreeze_last_n` + separate backbone learning rate + early stop on AUPRC. The experiment has not been run (needs data + GPU). |
| R-2.5 Inference service | Done | Backend adapter `ai/matcher.py`, claim templates, cached text features, `verifications.model_version/threshold_version/latency_ms`, `/api/ai/health` and `/api/ai/version`, ONNX + INT8 export function (not run). **Measured with real SigLIP-base on CPU: p50 660 ms, p95 772 ms (target < 1 s).** |
| R-2.6 Shadow mode | Infrastructure done | Every model's verdict stored; `VERIFICATION_PRIMARY` flag; fallback chain matcher → Gemini → human; dashboard AI tab (agreement, disagreements, precision vs dispatcher decisions, latency); Gemini pinned via `GEMINI_MODEL` (default `gemini-2.5-flash`, check it is current). The switch-over decision needs ≥200 reviewed reports. |
| R-2.7 Recapture detection | Partly done | Physically modelled synthetic moire, FFT features + SVM baseline (AUC > 0.9 on synthetic, split by source photo), MobileNetV3 + FFT CNN, runtime, backend hook (`IRD_CKPT_PATH`, `ird_score`). Live now without a model: a recycled photo (same dHash on a different incident > 2 km away) is a primary fraud verdict. **Not done: your ~300 photos and real screen recaptures, so the real-data AUC ≥ 0.9 goal is unproven.** |
| R-2.8 Classification + severity | Partly done | Zero-shot SigLIP classifier, linear probe, CORAL ordinal severity (rank-consistent), tested with injected encoders. Not trained on real labelled data; the dashboard shows Gemini's severity suggestion. |
| R-2.9 Job queue | Done | DB `jobs` table, atomic claim (`UPDATE … RETURNING`), exponential backoff, dead-letter, stale-job recovery; replaces thread-per-upload. Tests cover retries and restart recovery. |

## Phase 3: Resilience, mesh, scale

| Item | Status | What was done / evidence |
|---|---|---|
| R-3.1 Mesh gateway contract | Done | `POST /api/mesh/sync` (HMAC device signature, 300 s skew window), `mesh_bundles`, per-bundle ACKs, payload-hash integrity, escalation on merge, `/sosmesh` shim, device registration, `docs/openapi/mesh.yaml`, contract tests. **Live: 1,000 bundles at 67/s; the replay ACKed all 1,000 as `duplicate`.** |
| R-3.2 Mesh simulator | Done | `sim/mesh`: epidemic vs spray-and-wait vs gossip, 120 phones, 5 seeds. Gossip: P0 delivery 1.00, 26 tx per delivered P0 (epidemic 113), 69 energy per node (epidemic 153). `sim/mesh/results/RESULTS.md`. |
| R-3.3 Android app | Partly done | `sos-mesh-app/mesh-core` (Kotlin, **8 tests pass**): Bundle + payload hash, BundleStore, OfferHash (Bloom), GossipEngine (adaptive flooding, battery-aware relaying, burst window), wake scheduling, MultiTierAck, signed GatewaySync, DegradedAllocator. `app/`: foreground service, BLE advertise/scan, Room store, WorkManager sync, encrypted device secret, SOS screen, PWA deep link. **The app module is not compiled (no Android SDK here). The GATT transfer is an outline. WiFi Direct burst handoff is not implemented. No device tests.** |
| R-3.4 PWA degradation | Done | Connectivity banner (pings `/health`), outbox count, "SOS via mesh app" deep link; README says the PWA cannot do BLE mesh itself. |
| R-3.5 DB layer | Deviation | Versioned migration runner in `database.py` (v1 → v2 tested on a legacy DB) instead of Alembic. No SQLAlchemy repositories, no `DATABASE_URL`/Postgres CI. Per the plan, Postgres stays deferred; README and architecture no longer claim it; triggers documented in `capacity.md`. |
| R-3.6 Load + chaos | Done | `loadtest/run_load.py` (own runner instead of Locust): burst, duplicate storm (50 → 1 incident), 100-unit GPS swarm. Two scaling bugs found and fixed (O(n²) location fan-out, proximity-alert flood). Chaos cases covered by tests. `docs/capacity.md`. |
| R-3.7 Deployment | Written, not built | `docker-compose.yml` (backend, worker, redis, both apps, Caddy TLS, nightly backup, optional OSRM), Dockerfiles, `wsgi.py` + gunicorn, `docs/DEPLOYMENT.md`; `D:\Codeathon` paths fixed; Pi gateway URL and key from env; `requirements.txt` deleted. Not done: Sentry/OpenTelemetry, terraform (the claim was removed instead), an actual image build. |
| R-3.8 Allocator gaps | Done, plus findings | F-08 fixed (domain plumbing, scorer status logged); `GreedyFallbackAllocator` + tests; bbox from config; module2 slot table mirrored torch-free (test asserts equality); real benchmark (solve_rounds vs greedy at 100×150: 4.43 vs 4.89 km, 20 more units assigned, Wilcoxon p = 0.014); MARL described as a heuristic. **Found: `train.py` was a mock with placeholder metrics. Replaced with real imitation learning and a gate; the gate fails, so the scorer is disabled** (`resqnet-module2/docs/NEURAL_SCORER.md`). Also fixed: `solve_rounds` used 5 km for every neural feature, and the worker's embedding code never worked. Not done: batch-level fairness in the objective (Gini is only measured). |

## Phase 4: Research

| Item | Status | Notes |
|---|---|---|
| R-4.1 Evaluation protocol | Partly done | `docs/research/EVALUATION_PROTOCOL.md`. Dispatch and mesh evaluations are run; matcher, IRD and trust need the data listed above. |
| R-4.2 Ablations | Planned | Every ablation has a code hook; none run. |
| R-4.3 Contribution | Done | Recommendation: trust-aware crisis ingestion (mesh gossip as secondary; not the learned dispatch scorer). |
| R-4.4 Paper | Not started | `papers/refs.bib` template (verified citations only). Writing, related-work search and venue choice are author tasks. |

## Cross-cutting

* **Privacy:** `docs/PRIVACY.md` data map; `scripts/retention.py` (phones 30 days, media 90 days, fraud
  evidence kept) with a test; consent text in reporting and registration. Open: Gemini data-use
  terms (Q-11).
* **Licensing:** `LICENSE` (proprietary, matching the README), `NOTICE` (SigLIP, OSM/ODbL, Nominatim,
  OSRM, DisasterVQA status).
* **Docs:** README, `docs/ARCHITECTURE.md` and `backend/README.md` rewritten to match the code;
  capacity, deployment, SOS mesh, OpenAPI, ML README, model card. The PlantUML, BPMN and mesh
  design docs (Q-8) are not in the repo, so they could not be added.

## Bugs found during implementation (beyond the plan)

1. The PWA service worker served **API responses from cache forever** (stale incident data offline and online).
2. GPS broadcasts went to every responder (O(units²)); the swarm stalled at 100 units.
3. A new responder near many critical incidents got hundreds of proximity alerts in one burst.
4. `solve_rounds` computed neural pair features before distances existed (5 km for every pair).
5. The dispatch scorer's training loop was a mock with a hard-coded `validated: true` and invented metrics.
6. Mesh message de-duplication only worked within 500 m of an existing incident (now global by `msg_id`).

## What you need to do next

1. **Revoke the old Gemini key** (Google AI Studio), set a new one in `backend/.env`, then
   `git add -A && git commit` and push. Turn on branch protection so CI must pass.
2. Copy the matcher notebook, checkpoints and DisasterVQA export into `ml/` (weights to a private
   HF repo or Git LFS), confirm the dataset licence, then run `ml.matcher.train` / `calibrate` / `eval`.
3. Photograph ~300 scenes and re-photograph them off 3-4 screens; run `ml.ird.baseline --eval-real`.
4. Install the Android SDK, build `sos-mesh-app/app`, finish the GATT exchange, and run the hallway
   test with 4+ phones from 2+ manufacturers.
5. Start Docker Desktop and run `docker compose up --build` once before any demo.
6. Review the defaults used for Q-1 to Q-11 (table in the plan, §9); none were confirmed by you.

All work is uncommitted in the working tree. Nothing was pushed or sent to external services,
except package downloads (uv, npm, Gradle, Playwright) and the public SigLIP model from Hugging Face.
