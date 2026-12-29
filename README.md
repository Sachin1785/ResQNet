# ResQNet

Crisis reporting, verification and dispatch for city-scale emergencies (research prototype, Mumbai).

Citizens report emergencies from a PWA, by SMS, by voice, over an offline Bluetooth SOS mesh, or
automatically from IoT sensors. Every report goes through one ingestion path that de-duplicates it,
scores how much it can be trusted (photo verification, corroboration, recapture detection) and only
then lets the AI dispatcher send responders. Dispatchers see everything live on a command dashboard;
responders accept, navigate and chat from the field app.

> Status: working prototype with tests and CI. It is not certified for real emergency use.
> See [docs/IMPLEMENTATION_REPORT.md](docs/IMPLEMENTATION_REPORT.md) for what is done, what was
> measured, and what is still open.

## What is in the repo

| Path | What it is |
|---|---|
| `backend/` | Flask + Flask-SocketIO API (gevent). JWT auth + roles, single ingestion service, trust engine, assignment lifecycle, DB job queue, SMS/IoT/mesh/voice channels. SQLite (WAL) with versioned migrations. |
| `backend/ai_dispatch_worker.py` | Dispatch daemon. Uses the ResQNet allocator from `resqnet-module2` (multi-round Hungarian with team slots and synergy; the MCFP regional planner runs but its quotas are not yet applied) when torch is available, otherwise a greedy nearest-unit fallback. Only dispatches incidents the trust engine marks dispatchable. |
| `resqnet-module2/` | Allocation research code: `solve_rounds`, slots/synergy scoring, MCFP planner, EvolveGCN + pair-scorer models and a real imitation-learning `train.py` with a validation gate. Pre-registered 50-seed evaluation (`scripts/run_benchmarks_and_ablations.py`, frozen results in `results/v1-preregistered/`). |
| `crisis-command-dashboard/` | Next.js dashboard for dispatchers/admins: live map (deck.gl), review queue, geofence drawing, heatmap, per-incident chat, AI audit, simulation mode. |
| `field-responder-ui/` | Next.js PWA for citizens and responders: report (works offline), voice dispatcher, mission view with accept/decline, GPS over Socket.IO, incident chat. |
| `ml/` | ResQNetMatcher (SigLIP image-claim consistency): data pipeline, training, calibration, evaluation, runtime. Image recapture detection (synthetic moire + FFT/SVM baseline + CNN). Disaster classification and ordinal severity. |
| `sim/mesh/` | Discrete-time DTN simulator comparing epidemic, spray-and-wait and the ResQNet gossip protocol. |
| `sos-mesh-app/` | Android SOS Mesh app. `mesh-core` (protocol v2 logic, Kotlin/JVM, unit-tested) and `app` (full Android app: BLE GATT transport, foreground service, Room storage, signed gateway upload, field-trial mode with protocol selector and CSV logs; needs the Android SDK). |
| `sos-mesh-research/` | ONE simulator router (`SosMeshRouter.java`), scenario settings and reports. |
| `resqnet-visualizer/` | FastAPI simulation stream used by the dashboard's "Sim" mode. |
| `scripts/`, `loadtest/` | IoT/Pi gateway, mesh gateway simulator, retention job, TS enum generator, load test, e2e runner. |
| `docs/` | Architecture, privacy, capacity, deployment, mesh protocol + OpenAPI, research protocol, reports. |

## Quick start (local, no Docker)

Prerequisites: Python 3.14 (resqnet-module2's lock requires it) with [uv](https://docs.astral.sh/uv/), Node 22+.

```bash
# 1. API (creates the DB and prints one-time passwords for the seeded accounts)
cd backend
cp .env.example .env          # set SECRET_KEY; GEMINI_API_KEY etc. are optional
uv sync
uv run python app.py          # http://localhost:5000, Socket.IO on the same port

# 2. Dispatch worker (in another terminal; needs resqnet-module2's environment for the full allocator)
cd resqnet-module2 && uv sync --extra worker && cd ../backend
../resqnet-module2/.venv/Scripts/python ai_dispatch_worker.py     # Linux/macOS: .venv/bin/python
# set INTERNAL_EMIT_SECRET (same value for API and worker) or REDIS_URL so its events reach the UIs

# 3. Dashboard (dispatchers/admins) and field PWA (citizens/responders)
cd crisis-command-dashboard && npm ci && npm run dev        # http://localhost:3000/login
cd field-responder-ui && npm ci && npm run dev -- -p 3001   # http://localhost:3001
```

Seeded accounts: `admin`, `user1`-`user3` (dispatchers), `responder1`-`responder5`. Citizens register
in the PWA. Set `RESQNET_SEED_PASSWORD` before the first start to choose the seed password.

Full stack with TLS: `docker compose up --build` (see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)).

## Tests

```bash
cd backend && uv run pytest            # 196 API/ingest/trust/lifecycle/realtime/channel tests (+3 allocator tests in the torch env)
cd ml && uv run pytest                 # matcher data + calibration, IRD, classification
uv run --project backend python -m pytest sim/mesh/test_simulator.py
cd resqnet-module2 && uv run pytest    # allocator
cd sos-mesh-app && ./gradlew :mesh-core:test
bash scripts/run_e2e.sh                # PWA offline report e2e (Playwright)
```

CI runs all of these on pushes to `main` and on pull requests (`.github/workflows/ci.yml`).

The full setup, test, build and experiment runbook (both papers, ONE, Android, field trial) is
[GUIDE.md](GUIDE.md).

## Key design decisions

* **One ingestion path** (`backend/services/ingest.py`): web, SMS, mesh, voice and IoT reports share
  idempotency keys, 500 m / 24 h de-duplication inside one `BEGIN IMMEDIATE` transaction, severity
  escalation, and post-commit Socket.IO events.
* **Trust before dispatch** (`backend/services/trust.py`): the worker never auto-dispatches
  suspected fraud. Corroboration by a second reporter, a photo that matches the claim, a trusted
  source (IoT, dispatcher) or a dispatcher's confirmation makes an incident dispatchable; a critical
  report with no photo is dispatched immediately by policy.
* **Precision-first AI**: the matcher is calibrated to a precision target with an "abstain" band
  that falls back to Gemini and then to a human; every model's verdict is stored for shadow-mode
  comparison.
* **SQLite on purpose** for the demo: one API process, short transactions, measured headroom
  ([docs/capacity.md](docs/capacity.md)). PostgreSQL/PostGIS is a future migration, not a current feature.

## Documentation

[Architecture](docs/ARCHITECTURE.md) · [Implementation report](docs/IMPLEMENTATION_REPORT.md) ·
[Privacy](docs/PRIVACY.md) · [Capacity](docs/capacity.md) · [Deployment](docs/DEPLOYMENT.md) ·
[SOS Mesh protocol](docs/SOS_MESH.md) · [Mesh API](docs/openapi/mesh.yaml) ·
[ML](ml/README.md) · [Research protocol](docs/research/EVALUATION_PROTOCOL.md) ·
[Allocator benchmark](resqnet-module2/docs/BENCHMARK_RESULTS.md) ·
[Allocator v1 evaluation](resqnet-module2/docs/BENCHMARK_AND_EVALUATION_REPORT.md) ·
[SOS mesh algorithm (ONE)](docs/SOS_MESH_ALGORITHM_SPEC.md)

## Merged from

This branch combines three lines of work (December 2026):
- `FinalYear_Project` (b7172b6, 21e4d25): the rebuilt platform (auth and roles, ingestion, trust gate,
  assignment lifecycle, migrations, tests, CI, `ml/`, `sim/mesh/`, `sos-mesh-app/`), imported in one commit
  on top of `fyp`.
- `benchmark-eval` (4c70f56, e2b275b, e128bde): normalised scoring, survival decay, road closures, the
  pre-registered allocator evaluation, and the ONE simulator work.
- `sos` (f3fbc6c): the BLE GATT Android app. Its transport was ported into `sos-mesh-app/app`, which replaces it; the original stays on tag `pre-merge/sos`.

The original branches are tagged `pre-merge/fyp`, `pre-merge/benchmark-eval` and `pre-merge/sos`.

## License

Proprietary, all rights reserved (see [LICENSE](LICENSE)). Third-party components and data keep
their own licences ([NOTICE](NOTICE)).
