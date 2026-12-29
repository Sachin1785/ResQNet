# GUIDE.md: set up, test, build and run every ResQNet experiment

This is a runbook for an AI coding agent working on a separate, fully provisioned machine. Follow it in
order. Every command comes from a README, the CI workflow, a script or an argparse definition in this
repository; the source is given next to each block. Where two sources disagree, this guide follows the code
and says so.

Notation: `$REPO` is the repository root. Commands are bash unless marked **Windows**. On Windows, run the
bash blocks in Git Bash, or use the PowerShell equivalents given. Python virtual environments are
`.venv/bin/python` on Linux/macOS and `.venv/Scripts/python` on Windows.

---

## 0. Purpose and ground rules

**Goal.** Set up every component, run every test suite, build every app, run the experiments for both papers
(allocation and SOS mesh), run the phone field trial if phones are available, and report back using the
template in section 8.

**Rules. Read these before you start.**

1. **Branch.** Work on branch `integration` only. Never push to `main` and never merge into `main`. Do not
   push `integration` either unless the user asks.
2. **Commits.** Do not add `Co-Authored-By` lines or any other attribution trailer.
3. **Never fabricate results.** Every number you report must come from a file this machine produced. If a
   step did not run, say so. If a run produced nothing, report that.
4. **Results stay local.** Experiments write to `$REPO/results/` (not git-ignored). Do not `git add`
   anything under `results/` unless the user asks. The same goes for other generated files that would show
   up in `git status`: retrained `resqnet-module2/weights/*`, `sim/maps/mumbai.wkt(.json)`,
   `sos-mesh-app/app/schemas/`, `research/uv.lock`. List them in your report instead.
5. **Stop after two failures.** If a step fails twice (after one fix attempt), stop that track, record the
   full error output, and report. Carry on with tracks that do not depend on it.
6. **You may fix these yourself:** compile errors, wrong imports, API signature mismatches, bugs in test
   code, and small mismatches between components (a renamed field, a wrong path). Make **one commit per fix**
   with a clear message, e.g. `sos-mesh-research: fix MessageRouter.addToMessages visibility`.
7. **Do NOT change any of these without asking the user first:**
   - protocol rules or constants in `docs/SOS_MESH_PROTOCOL_V2.md` (or their copies in `sim/mesh/constants.py`,
     mesh-core `ProtocolConfig`, the ONE settings);
   - metric definitions (`resqnet/eval/metrics.py`, `sim/mesh/simulator.py` metrics, `analyze_field_logs.py`);
   - the J objective (`J = 0.4 E + 0.4 (1 - G) S + 0.2 min_f`);
   - seeds or seed ranges (allocation: tuning 0-199, v1 test 200-249, v2 test 1000-1999; `train.py`
     ranges; mesh seed counts);
   - pre-registered configs (`resqnet-module2/configs/preregistered_evaluation_protocol.json`,
     `resqnet-module2/experiments/configs/*.yaml`, `sim/mesh/configs/*.json`, `sos-mesh-research/one/settings/`
     except the Mumbai `worldSize` step in 6.2.5);
   - the crosscheck equivalence margins (`crosscheck_compare.py --abs-margin 0.05 --rel-margin 0.10`, the
     defaults), and in particular not after seeing results;
   - the logic of any baseline;
   - anything that would make results look better: hyperparameters to pass the neural gate, timeouts to
     drop slow tasks, removing failing seeds, and so on.
   If a fix would touch any of these, stop and ask.
8. **Frozen material, never regenerate or overwrite:** `resqnet-module2/results/v1-preregistered/`,
   `sim/mesh/results/` (do not use `--legacy-out sim/mesh/results`), `sim/mesh/legacy_v1.py`,
   `sos-mesh-research/reports/`.
9. **Clean tree before results.** `train.py`, `experiments/run.py` and both mesh runners record the git
   commit and a dirty flag. Commit your fixes **before** you start a run you will report.

---

## 1. Prerequisites

| Tool | Version | Why | Verify |
|---|---|---|---|
| Git | any recent | clone; ONE checkout | `git --version` |
| Python | **3.14** (resqnet-module2 needs `>=3.14`; backend `>=3.13`; research `>=3.12`; ml `>=3.11`; sim/mesh 3.10+) | all Python parts | `python --version` |
| uv | recent | every Python environment | `uv --version` |
| Node.js + npm | **22** (CI and the root README use 22; do not go below 20) | dashboard, PWA, Playwright | `node --version` and `npm --version` |
| JDK | **17 or 21**, not newer (Gradle 8.11.1 does not support newer JDKs) | Android/mesh-core Gradle build, ONE | `java -version` and `javac -version` |
| Android SDK | platform **35** + build-tools (Android Studio Ladybug or newer, or command-line tools) | `sos-mesh-app/app` | `adb version`; check `platforms/android-35` exists under the SDK folder |
| Emulator or phones | an API 35 emulator for instrumented tests; **2+ physical Android phones** (2-10) for the field trial | instrumented tests, field trial | `adb devices` lists the device as `device` |
| Docker + Compose | optional | full-stack smoke test (3.9 / 4.10) | `docker --version` and `docker compose version` |
| Visual C++ 2015-2022 Redistributable (x64) | Windows only | torch DLLs load | after module2 setup: `uv run python train.py --help` in `resqnet-module2` does not fail with a DLL error |
| bash + curl | Git Bash on Windows | `scripts/run_e2e.sh`, `run_batch.sh` | `bash --version`, `curl --version` |
| Linux only: `portaudio19-dev` | | PyAudio in the backend (CI installs it) | `sudo apt-get install -y portaudio19-dev` (from CI) |
| Internet | | OSM map download (osmnx), cloning ONE, package installs | |

Python version note: `resqnet-module2/pyproject.toml` and its `uv.lock` require 3.14, so use 3.14
everywhere (the root README says the same). uv chooses an interpreter per project from
`requires-python`.

Node version note: the root README says "Node 22+", CI uses 22. Use 22.

---

## 2. Clone and layout

```bash
git clone https://github.com/Sachin1785/ResQNet.git
cd ResQNet
git checkout integration
git log --oneline -1
```

If `integration` does not exist on the remote, stop and ask the user to push it.

**Layout.** `backend/` is the Flask + Socket.IO API, the trust engine, the DB migrations and the AI dispatch
worker (`ai_dispatch_worker.py`). `resqnet-module2/` is the allocation research code: `solve_rounds`, the
MCFP planner, the neural scorer and `train.py`. Its `experiments/` directory is the v2 allocation paper
pipeline; `results/v1-preregistered/` is frozen. `research/` holds the shared statistics (`stats.py`) used by
both papers. `ml/` is the image-claim matcher, recapture detection and classification. `crisis-command-dashboard/`
(dispatchers) and `field-responder-ui/` (citizen/responder PWA, Playwright e2e) are Next.js apps.
`sim/mesh/` is the Python DTN simulator for the mesh paper, and `sim/maps/` builds the shared Mumbai street map.
`sos-mesh-research/` holds the ONE simulator classes, settings, batch scripts and report parsers (ONE itself
is cloned into `sos-mesh-research/sim/`). `sos-mesh-app/` is the Android app (`app/`) plus the pure-Kotlin
protocol library (`mesh-core/`). `docs/` has the protocol spec (`SOS_MESH_PROTOCOL_V2.md`), the experiment
contract (`docs/research/ALLOCATION_EXPERIMENTS_SPEC.md`) and the deployment docs. `scripts/` has the e2e
runner, the mesh gateway simulator and the TS enum generator. `resqnet-visualizer/` and `loadtest/` are not
needed for this guide.

---

## 3. Setup per component

Run each step from `$REPO` unless the block starts with `cd`.

### 3.1 backend

Source: `backend/README.md`, root README, CI job `backend`.

```bash
cd backend
cp .env.example .env          # set SECRET_KEY; GEMINI_API_KEY etc. are optional
uv sync --frozen              # CI; plain `uv sync` in the README
```

In `backend/.env` set at least: `SECRET_KEY` (long random string), `RESQNET_SEED_PASSWORD` (so you know the
seeded accounts' password), and `INTERNAL_EMIT_SECRET` (same value for API and worker, so worker events reach
the UIs). Leave the external-service keys empty.

Note: `RESQNET_SCORER_DOMAIN` (`.env.example`: `knn`) must be a domain that `train.py` validated, i.e. one
listed in `resqnet-module2/weights/manifest.json` under `domains` (`road` or `knn`). Otherwise the worker
logs `neural_scorer: DISABLED` and dispatches with the classical scorer. That is expected while no domain passes
the gate, and it does not affect any test or experiment.

**Verify:**
```bash
uv run ruff check .                                 # CI
uv run python ../scripts/gen_states_ts.py --check   # CI: generated TypeScript enums are up to date
```
Pass: ruff prints no errors; the check exits 0.

If it fails: on Linux, a PyAudio build error means `portaudio19-dev` is missing (see section 1). On
Windows, check which Python uv picked (`uv run python --version`). If PyAudio has no wheel for it, report it
and do not edit `pyproject.toml`.

### 3.2 resqnet-module2 (allocator, training, allocation experiments)

Source: CI job `module2-and-worker`, `resqnet-module2/experiments/README.md`.

`pyproject.toml` added `pyyaml` and `matplotlib` (the experiment pipeline), but `uv.lock` was not
regenerated: it has no `pyyaml` or `matplotlib` entry. Re-lock first. This changes `uv.lock`; commit it
as its own commit (`resqnet-module2: re-lock for pyyaml and matplotlib`).

```bash
cd resqnet-module2
uv lock                                    # experiments/README.md: "Re-lock with uv lock on the test machine"
uv sync --extra test --extra worker        # CI; brings torch, torch_geometric, scipy, pandas, pyyaml, matplotlib
```

torch comes from PyPI as declared in `pyproject.toml` (no extra index is configured). On Windows torch needs
the Visual C++ Redistributable.

**Verify:**
```bash
uv run python train.py --help
uv run python experiments/run.py --config experiments/configs/smoke.yaml --dry-run   # prints the task count, runs nothing
```
Pass: both exit 0. The experiments README lists 288 tasks for `smoke`; the dry run should print that count.

### 3.3 ml

Source: `ml/README.md`, CI job `ml`.

```bash
cd ml
uv sync                    # numpy/sklearn: calibration, IRD baseline, classification, tests
uv run ruff check .        # CI
```
The `torch` extra (`uv sync --extra torch`) is only needed for matcher training. The data and checkpoints are
not in the repository, so matcher training is out of scope here.

### 3.4 research environment (shared statistics; mesh analysis)

Source: `research/README.md`, `sos-mesh-research/README.md` section 2.

```bash
uv sync --project research
```
There is no committed `research/uv.lock`; uv creates one. Do not commit it unless asked.

### 3.5 Dashboard and PWA

Source: root README, CI jobs `web` and `pwa-e2e`.

```bash
cd crisis-command-dashboard && npm ci && cd ..
cd field-responder-ui && npm ci && npx playwright install --with-deps chromium && cd ..
```
(`--with-deps` installs Linux system libraries; on Windows/macOS Playwright installs the browser only.)

Do not run `npm run lint`: `eslint` is not a dependency in either `package.json`.

### 3.6 sim/mesh (Python DTN simulator)

Source: `sim/mesh/README.md`. The simulator and runner use only the standard library (Python 3.10+); the
analysis uses the research environment.

```bash
python -m sim.mesh.run_experiments --list
```
Pass: a table of experiments and run counts (`smoke` 24, `main` 240, ...). If `python` is not on `PATH`,
run the same module through uv with no project, as CI does: `uv run --no-project python -m sim.mesh.run_experiments --list`.

### 3.7 ONE simulator

Source: `sos-mesh-research/README.md` sections 2 and 4, `run_batch.sh`, `run_batch.ps1`.

```bash
git clone https://github.com/akeranen/the-one.git sos-mesh-research/sim   # git-ignored
git -C sos-mesh-research/sim rev-parse HEAD                               # record this commit in the report
```
The v2 classes were written against current master. The old v0 run used `c973bfb`; do not check it out
unless master fails to compile and the user agrees.

Compile (ONE once into `sim/target/`, then the ResQNet classes in `one/` and `SosMeshRouter.java`):
```bash
sos-mesh-research/run_batch.sh --compile-only                                           # Linux / macOS
powershell -ExecutionPolicy Bypass -File sos-mesh-research\run_batch.ps1 -CompileOnly   # Windows
```
Pass: the log ends with `compile OK`. **These classes have never been compiled.** If compilation fails, go
through "ONE API calls to check first" in 4.13, fix, commit per fix, and recompile. To force a rebuild of ONE
itself, delete `sos-mesh-research/sim/target/.one_compiled`.

```bash
sos-mesh-research/run_batch.sh --list        # Windows: ... run_batch.ps1 -List
```

### 3.8 Android (`sos-mesh-app`)

Source: `sos-mesh-app/README.md`, `settings.gradle.kts`, `gradle/wrapper/gradle-wrapper.properties` (Gradle
8.11.1), `build.gradle.kts` (AGP 8.7.3, Kotlin 2.0.21, KSP 2.0.21-1.0.28).

```bash
cd sos-mesh-app
echo "sdk.dir=/path/to/Android/Sdk" > local.properties      # or set ANDROID_HOME
```
(Windows: `gradlew.bat` instead of `./gradlew` everywhere below. In `local.properties` escape backslashes or
use forward slashes, e.g. `sdk.dir=C:/Users/<you>/AppData/Local/Android/Sdk`.)

`settings.gradle.kts` includes `:app` only when `local.properties` has `sdk.dir`, or `ANDROID_HOME` /
`ANDROID_SDK_ROOT` is set. Without one of these, only `mesh-core` builds. Make sure `JAVA_HOME` points to
JDK 17 or 21 (`org.gradle.java.installations.auto-download=false`, so Gradle will not fetch one).

**Verify:** the first Gradle call downloads Gradle 8.11.1 and the dependencies:
```bash
./gradlew :mesh-core:test
```

---

## 4. Test phase (in this order)

Record for every suite: the command, passed / failed / skipped counts, and the duration. Paste the full
output of any failure into the report.

### 4.1 Backend pytest and the CI coverage gate

```bash
cd backend
uv run pytest                                                                             # README
uv run pytest -q --cov=routes --cov=utils --cov=services --cov=auth --cov-fail-under=60   # CI gate
```
Pass: `0 failed`, and the second command does not fail the coverage gate. `tests/test_worker_module2.py` is
skipped here (it runs only where torch is installed; see 4.2).

### 4.2 module2 pytest (allocator, new invariant and eval tests) and the worker against the real allocator

```bash
cd resqnet-module2
uv run pytest -q                                                                          # CI: whole suite
uv run pytest tests/test_dispatch_invariants.py tests/test_mcfp_guidance.py tests/test_train_keys.py -q
uv run pytest tests/test_eval_metrics.py tests/test_baselines.py tests/test_exact_mip.py -q   # experiments/README.md
```
The second and third lines re-run the new test files from the spec (section 1 of
`ALLOCATION_EXPERIMENTS_SPEC.md`) on their own, so you can report them separately. Pass: `0 failed`.

Worker against the real allocator (CI step, run from `backend/` with module2's interpreter):
```bash
cd backend
uv pip install --python ../resqnet-module2/.venv/bin/python flask-cors flask-limiter pillow twilio pyjwt google-genai elevenlabs gevent gevent-websocket
../resqnet-module2/.venv/bin/python -m pytest -q tests/test_worker_module2.py
```
Windows: replace `../resqnet-module2/.venv/bin/python` with `../resqnet-module2/.venv/Scripts/python`.
Pass: `0 failed`, nothing skipped.

### 4.3 research statistics

```bash
uv run --project research --extra test pytest research/test_stats.py -q
```

### 4.4 ml

```bash
cd ml
uv run pytest -q
```

### 4.5 sim/mesh

```bash
uv run --no-project --with pytest python -m pytest -q sim/mesh/test_simulator.py
```
Source: CI and `sim/mesh/README.md`. The root README gives `uv run --project backend python -m pytest ...`
instead; CI avoids the backend env because it needs portaudio for PyAudio. Use the CI form.

### 4.6 mesh-core (Kotlin)

```bash
cd sos-mesh-app
./gradlew :mesh-core:test            # CI adds --no-daemon
```
Report: `sos-mesh-app/mesh-core/build/reports/tests/test/index.html`.

### 4.7 Android app: unit tests, Room/KSP, assembleDebug, instrumented tests

```bash
cd sos-mesh-app
./gradlew :app:testDebugUnitTest                             # app JVM unit tests
./gradlew :app:assembleDebug                                 # app/build/outputs/apk/debug/app-debug.apk
```
Room's annotation processor runs through KSP inside these tasks (`ksp("androidx.room:room-compiler:2.6.1")`,
`room.schemaLocation = app/schemas`). The repo documents no separate KSP task. If a KSP step fails, its
errors are prefixed `[ksp]` in the Gradle output.

**First-compile risks (the app has never been built, per `sos-mesh-app/README.md` "Known limitations"):**
- Version set: Gradle 8.11.1, AGP 8.7.3, Kotlin 2.0.21 + Compose compiler plugin 2.0.21, KSP 2.0.21-1.0.28,
  Room 2.6.1, Compose BOM 2024.12.01, WorkManager 2.10.0, compileSdk/targetSdk 35, minSdk 26. Do not bump
  versions to get past an error without trying a code fix first. If a bump is unavoidable, keep
  Kotlin, KSP and the Compose plugin in lock-step and give it its own commit.
- Room/KSP: entity, DAO and `@Database` errors show up at KSP time. `MeshDatabase` has `exportSchema = true`,
  so a successful build writes `app/schemas/...json` (new untracked files; ask before committing).
- `RoomBundleStore` must override `recentDelivered` (the mesh-core default returns an empty list, so the
  phone would never send ACKs) and should override `admit` to run in a transaction (`mesh-core/README.md`).
  Check both overrides exist.
- `org.json` is only a stub in `android.jar`. The JVM tests use the real `org.json:json` from
  `testImplementation`, and `unitTests.isReturnDefaultValues = true`.

Instrumented tests (Room store contract, two-node loopback contact sequence, foreground service). Start an
API 35 emulator (create it in Android Studio's Device Manager) or connect a phone with USB debugging on, then:
```bash
adb devices                                                  # device must be listed as "device"
./gradlew :app:connectedDebugAndroidTest
```
Pass: `BUILD SUCCESSFUL`. The report is under `app/build/reports/androidTests/connected/`. These tests use a
loopback link, not a real radio. BLE contacts between devices are only tested in the field trial (section 7).

### 4.8 Web: type check, production build, PWA offline e2e

For each app (CI matrix `web`):
```bash
cd crisis-command-dashboard && npx tsc --noEmit && npm run build && cd ..
cd field-responder-ui && npx tsc --noEmit && npm run build && cd ..
```

PWA offline report e2e (CI job `pwa-e2e`; needs `backend` synced (3.1) and Playwright chromium (3.5)):
```bash
bash scripts/run_e2e.sh
```
The script starts a throwaway backend on port 5055 (temp DB, seed password `E2e-Seed-123`, rate limit off),
builds the PWA against it, serves it on port 3105, waits for both, and runs
`npx playwright test` (`field-responder-ui/e2e/offline-report.spec.ts`). Pass: Playwright reports all tests
passed. Note: `playwright.config.ts` refers to `e2e/README.md`, which does not exist. That is harmless; just
mention it. If it fails, the logs are in the temp dir the script created (`api.log`, `build.log`, `pwa.log`).

### 4.9 DB migration upgrade test

```bash
cd backend
uv run pytest tests/test_migration.py -q
```
This builds a legacy (pre-migration) SQLite DB, runs `init_db()` twice, and asserts the upgrade to schema
v2 keeps the data (password hashing, role mapping, UTC timestamps, assignment backfill, no leftover
`_legacy_` tables). It is part of 4.1 already; run it alone so you can report it separately. Pass: `0 failed`.

### 4.10 docker compose (optional)

Source: `docs/DEPLOYMENT.md`, `docker-compose.yml`.
```bash
cp backend/.env.example .env      # at minimum: SECRET_KEY (long random string)
docker compose config             # validates
docker compose up --build -d
docker compose logs backend | grep -A12 "Seeded accounts"   # one-time passwords, first start only
```
Check: https://localhost (dashboard), https://field.localhost (PWA), https://localhost/health (backend).
The images have never been built (DEPLOYMENT.md says so), so build failures are expected first-time
problems. Report them and fix only obvious path or command errors. `docker compose down` when done.

### 4.11 End-to-end dispatch smoke test (API + worker: report in, unit dispatched)

`scripts/run_e2e.sh` (4.8) covers the PWA offline report only. The repo has **no script** for "report ->
dispatch". The steps below come from the root README (start commands) and the route code
(`routes/auth.py`, `routes/incidents.py`, `routes/personnel.py`). Use a throwaway DB.

Terminal 1, API (in `backend/.env` set `DATABASE_PATH`, `IOT_DATABASE_PATH`, `UPLOAD_FOLDER` to a temp
folder, plus `SECRET_KEY`, `RESQNET_SEED_PASSWORD`, `INTERNAL_EMIT_SECRET`):
```bash
cd backend
uv run python app.py          # http://localhost:5000
```

Terminal 2, worker with the full allocator (root README):
```bash
cd backend
../resqnet-module2/.venv/bin/python ai_dispatch_worker.py     # Windows: ../resqnet-module2/.venv/Scripts/python
```
Expect a JSON log line `dispatch worker ready` with `"allocator": "resqnet-mwm"`. `greedy` with a
`module2: import failed: ...` reason means the module2 stack did not import; that is a failure to report.
Then expect `listening`.

Terminal 3:
```bash
# 1. log in as admin (seed password from RESQNET_SEED_PASSWORD); copy access_token from the response
curl -s -X POST http://localhost:5000/api/auth/login -H "Content-Type: application/json" \
     -d '{"username": "admin", "password": "<RESQNET_SEED_PASSWORD>"}'
TOKEN=<access_token>

# 2. give the seeded responders (personnel ids 1-5) positions inside DISPATCH_BBOX (Mumbai)
for id in 1 2 3 4 5; do
  curl -s -X PUT http://localhost:5000/api/personnel/$id/location -H "Authorization: Bearer $TOKEN" \
       -H "Content-Type: application/json" -d '{"lat": 19.07, "lng": 72.88}'
done

# 3. create a critical report (staff source = trusted; critical without photo is dispatchable by policy)
curl -s -X POST http://localhost:5000/api/incidents -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"title": "Smoke test fire", "type": "fire", "severity": "critical", "lat": 19.0760, "lng": 72.8777}'

# 4. after a few poll cycles (DISPATCH_POLL_SECONDS, default 3 s)
curl -s "http://localhost:5000/api/assignments?active=1" -H "Authorization: Bearer $TOKEN"
```
Pass: the worker logs `dispatched units`, and step 4 returns at least one assignment for the new incident.
Also open the dashboard (`npm run dev` in `crisis-command-dashboard`, http://localhost:3000/login) and check
that the incident and assignment appear live. Stop all processes afterwards.

Optional, mesh gateway path (needed before the field trial anyway, see 7.1): register a gateway and run
`scripts/mesh_gateway_sim.py`, which pushes bundles to `/api/mesh/sync` and checks idempotency.

### 4.12 Test-phase summary

Before moving to section 5, every suite in 4.1-4.9 (and 4.11) must pass or be reported as failed with
output. The experiments depend on: 4.2 (allocation), 4.3 (both analyses), 4.5 (Python mesh), and the ONE
compile from 3.7.

### 4.13 ONE API calls to check first (from `sos-mesh-research/README.md` section 8)

The classes were written from memory of ONE master (v1.6). If the compile in 3.7 fails, check these first:
1. `MessageRouter.removeFromIncomingBuffer(String, DTNHost)`, `isIncomingMessage(String)`,
   `addToMessages(Message, boolean)`, `removeFromMessages(String)` are assumed `protected`.
2. `MessageRouter.init(DTNHost, List<MessageListener>)` is assumed public and overridable.
3. `ActiveRouter.transferDone(Connection)`, `transferAborted(Connection)`, `isTransferring()`,
   `startTransfer(Message, Connection)`, `changedConnection(Connection)` are assumed overridable or callable.
4. Constants `DENIED_UNSPECIFIED`, `DENIED_OLD`, `DENIED_NO_SPACE`, `TRY_LATER_BUSY`, `RCV_OK`.
5. `Message.setReceiveTime(double)`, `getHopCount()`, `getHops()`, `updateProperty(String, Object)`.
6. `core.DTNSim.registerForReset(String)` with `public static void reset()`.
7. `DTNHost.toString()` = group id + address, set before router `init` (alternative: `GroupN.gateway = true`).
8. `input.ExternalEvent(double)` constructor, `processEvent(World)`, `World.getHosts()`,
   `EventQueue {nextEvent(), nextEventsTime()}`.
9. `report.Report` no-arg constructor + `init()`, protected `write(String)`, `getSimTime()`,
   `SimScenario.getInstance().getHosts()`.
10. `StationaryMovement` key `nodeLocation`; `RandomWaypoint` speed per leg; run-index arrays `[a; b]`;
    `core.DTNSim -b first:last`.
11. `default_settings.txt` in `sim/` loaded as defaults; check `run.log` for unexpected groups or interfaces.

Fix the call sites so they match ONE's real API, without changing behaviour. Each fix gets its own commit.

---

## 5. Allocation paper experiments (`resqnet-module2`)

Contract: `docs/research/ALLOCATION_EXPERIMENTS_SPEC.md`. Pipeline: `resqnet-module2/experiments/README.md`.
All commands run from `resqnet-module2/`. Outputs go to `$REPO/results/paper-allocation/<experiment>/`.

**Frozen v1:** `results/v1-preregistered/` must not be regenerated or overwritten. Do not run
`scripts/run_benchmarks_and_ablations.py` as part of this guide.

### 5.1 Retrain the neural scorer (`train.py`)

`resqnet_neural` reads `weights/resqnet_scorer.pt` and `weights/manifest.json`. The committed manifest is
from an older run. The `neural` experiment is meant to use a scorer retrained with the fixed `train.py`.

```bash
uv run python train.py --quick                  # smoke run into weights/quick/, never validated
uv run python train.py                          # full run into weights/ (CPU, tens of minutes; estimate from train.py docstring)
```
Commit all fixes before the full run (the manifest records `git_commit` and `git_dirty`). Do not change
seeds or hyperparameters. The defaults are the protocol (train 10000-11499, val 0-199, holdout
11500-11699, epochs 12, batch 16, lr 1e-3, wd 1e-4, hidden 64, seed 1337). The script refuses reserved
test seeds by itself.

**Manifest gate check** (`weights/manifest.json` after the full run; `weights/quick/manifest.json` after `--quick`):
- `quick` is `false` (full run) and `true` (quick run). The quick run must have `validated: false`, `domains: []`.
- `validated` and `domains`: a domain is listed only if mean val regret(student) < mean val regret(straight-line
  `solve_rounds` v2) (`gate_rule`). **Either outcome is a valid result.** If no domain passes, the scorer is a
  negative result, and `resqnet_neural` will be skipped (and logged) in the experiments. Do not retune to make
  it pass.
- `git_dirty` is `false`; `data.seeds` shows the default ranges; `metrics.val`/`metrics.test` exist for `knn` and
  `road`; `history` has 12 epochs.
- The full run overwrites the tracked `weights/resqnet_scorer.pt` and `weights/manifest.json`. Do not commit
  them unless the user asks. Record the manifest's `validated`, `domains`, `git_commit` in the report.

### 5.2 Pipeline tests, then the smoke experiment

```bash
uv run pytest tests/test_eval_metrics.py tests/test_baselines.py tests/test_exact_mip.py -q
uv run python experiments/run.py --config experiments/configs/smoke.yaml --workers 4
uv run python experiments/analyze.py --experiment smoke
uv run python experiments/plots.py --experiment smoke
```
Runtime estimate (experiments README, not measured): 1-3 min. Check `results/paper-allocation/smoke/`:
`raw.csv`, `skipped.csv`, `run_info.json`, `summary.csv`, `tests.csv`, `sanity.json`, `tables/`, `figures/`.
Smoke is a pipeline check, not a result. Every check in 5.4 must pass on smoke before you start the full
runs. If any `resqnet*` task errors with "missing arguments", the `solve_rounds` v2 keyword arguments are
missing (experiments README, Requirements). Report that; it is not a pipeline bug.

### 5.3 Full experiments

Run `--dry-run` first for each one and compare its task count with the experiments README table. Then run.

```bash
uv run python experiments/run.py --config experiments/configs/main.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/ablation.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/sensitivity_lambda.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/sensitivity_weights.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/road_closures.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/surge.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/optimality_gap.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/neural.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/scaling.yaml --workers 1   # runtimes: 1 worker
```

Runtime estimates (from `resqnet-module2/experiments/README.md`; "from operation counts, not measured"):

| id | Tasks | Runtime estimate |
|---|---|---|
| `main` | 8,000 | 0.5-2 h with 8 workers (150x150 dominates) |
| `ablation` | 1,600 | 5-15 min |
| `sensitivity_lambda` | 4,200 | 5-15 min |
| `sensitivity_weights` | 13,200 | 10-30 min |
| `road_closures` | 11,200 | 10-30 min |
| `surge` | 2,000 | 10-30 min |
| `optimality_gap` | 2,000 | 5-15 min |
| `neural` | 1,200 | 5-20 min |
| `scaling` | 960 | 0.5-2 h with 1 worker (400x400 dominates) |

Run `neural` (and `ablation`, which has a neural-on variant) only after the full `train.py` run in 5.1.
Run `scaling` alone on an otherwise idle machine: its runtimes are a result. Record the measured wall time of
each experiment; the estimates above should be replaced with measured values in the report.

Flags (from `run.py` argparse): `--resume` continues after an interruption. `--retry-timeouts` (with
`--resume`) reruns timed-out tasks. `--workers 0` runs in-process with no timeout (debugging only).
`--dry-run`, `--out-root DIR`, `--max-errors N` (default 20). `--seeds` overrides the seeds but must stay in
1000-1999; do not use it for reported runs. Without `--resume`, `run.py` refuses to touch an existing
`raw.csv`. If a config hash changes, it refuses to append: move the old directory away (do not delete
it) and report why the hash changed.

### 5.4 Analysis and figures

```bash
uv run python experiments/analyze.py --all
uv run python experiments/plots.py --all
```
Per experiment this writes `summary.csv`, `tests.csv`, `tables/*.tex`, `figures/*.pdf` and `sanity.json`.
`analyze.py` prints "Some sanity checks failed; see sanity.json before using these numbers." if any check
fails. A FAIL means the numbers must not be used until it is explained.

**Sanity checks to confirm in every `sanity.json`** (experiments README, "Sanity checks"):
- `opt_gap_nonnegative`, `opt_gap_syn_nonnegative`: every gap >= 0. A negative gap is a bug.
- `mip_all_optimal`: HiGHS proved optimality on every small instance (non-optimal solves are excluded from gaps and counted).
- `greedy_delta_j_not_degenerate`: Greedy-dJ never returns an empty plan, and its mean G < 0.99.
- `<method>_one_to_one` for `round_robin`, `hungarian_distance`, `teacher_hungarian`, `legacy_v1_neural`: max units per incident is 1.
- `J_in_range`: 0 <= J <= 1.
- `balanced_design`: every (size, sweep, method) has the same number of seeds.
- `skipped_or_failed`: only `skipped` entries (expected for `resqnet_neural` if the manifest does not validate the domain); any timeout or error is a FAIL. Look in `skipped.csv`.

Also check by hand (same README): `resqnet_lambda0` J differs from `resqnet` J only through the survival
term (same assignment); `resqnet_no_slots` has `max_units_per_incident` 1; `resqnet_rounds1` has `rounds_used`
1; in `road_closures`, `unreachable_pairs` grows with the closure fraction, and informed and stale coincide at
fraction 0.

---

## 6. Mesh paper experiments

### 6.1 Python simulator (`sim/mesh`)

All commands from `$REPO`. Outputs go to `results/paper-mesh/python/<experiment>/` and `results/paper-mesh/analysis/`.

**6.1.1 Tests** (already done in 4.5):
```bash
uv run --no-project --with pytest python -m pytest -q sim/mesh/test_simulator.py
```
The suite includes `test_censored_latency_counts_undelivered_bundles`, which checks the censoring-aware latency
metrics (6.1.6).

**6.1.2 Smoke**
```bash
python -m sim.mesh.run_experiments --experiment smoke
uv run --project research python sim/mesh/analyze.py --experiments smoke
```
Check: exit code 0 (the runner exits 1 if any run is missing); `results/paper-mesh/python/smoke/raw.csv`,
`latencies.csv`, `run_info.json` exist; `results/paper-mesh/analysis/` has `summary_smoke.csv`, `tests_smoke.csv`,
`README_generated.md`. Note `cpu_s_this_invocation` from `run_info.json` to extrapolate the rest.

**6.1.3 Legacy reproduction check** (the frozen v1 simulator must regenerate the committed file exactly)
```bash
python -m sim.mesh.run_experiments --legacy
python -c "import json,sys; print(json.load(open(sys.argv[1])) == json.load(open(sys.argv[2])))" results/paper-mesh/python/legacy_v1/results.json sim/mesh/results/results.json
```
Pass: prints `True`. (`RESULTS.md` differs only in the wall-time line.) Never use
`--legacy-out sim/mesh/results`.

**6.1.4 OSM map build** (needs internet and osmnx)
```bash
uv run --with osmnx python sim/maps/build_osm_wkt.py
```
Writes `sim/maps/mumbai.wkt` and `sim/maps/mumbai.wkt.json` (default bbox `72.8435 19.0310 72.8625 19.0490`, do
not change it). **Write down the extent the script prints**; ONE's Mumbai scenario needs it (6.2.5). Do not
commit the map unless asked. Without the map, the `mobility` experiment is skipped with a message.

**6.1.5 All experiments**
```bash
python -m sim.mesh.run_experiments --experiment main --workers 8     # time this one first
python -m sim.mesh.run_experiments --all                             # every experiment except smoke
```
`--all` includes `crosscheck` (needed for 6.2.4), `legacy_oracle` and `sensitivity_p0_awake`. That last
one (`configs/sensitivity_p0_awake.json`) is the default scenario with the spec 4.7 "P0 carriers stay awake"
rule off for every protocol (`p0_keeps_awake: false`): all 8 methods, 30 seeds, 240 runs. If you run
experiments one at a time, add it explicitly:
`python -m sim.mesh.run_experiments --experiment sensitivity_p0_awake`. Runs are resumable: each run writes
`runs/<method>__<config_hash>__s<seed>.json`, and rerunning skips existing shards. `--force` redoes them.
`--workers` defaults to CPU count - 1. Do not use `--seeds` for reported runs.

Runtime estimate (from `sim/mesh/README.md`, "estimates, not measured"): a 1 h, 120-phone run takes "a few
seconds to about 15 s"; summed over every experiment "on the order of 30 CPU-hours (about 2 h on 16
workers), possibly off by a factor of 3 either way". `lifetime` (12 h runs) and `n_nodes` (480 phones) are
the most expensive.

**6.1.6 Analysis**
```bash
uv run --project research python sim/mesh/analyze.py
```
Writes `results/paper-mesh/analysis/summary_*.csv`, `tests_*.csv`, `tables/*.tex`, `figures/*.pdf`,
`README_generated.md`.

Latency metrics (`sim/mesh/README.md`, "Latency metrics"): `latency_median_s*` and `latency_p90_s*` cover
delivered bundles only. Protocol comparisons therefore use two censoring-aware metrics computed over **all
created** bundles (`_censored_lat_stats` in `simulator.py`):
- `latency_rmean_s[_p0|_p1|_p2]`: restricted mean; an undelivered bundle counts as its remaining run time.
- `latency_t50_s[_p0|_p1|_p2]`: time after creation by which half of the created bundles were delivered. If
  fewer than half were delivered, it is the run length and `latency_t50_censored[_pk]` = 1.
`analyze.py` tests on `latency_rmean_s_p0` and `latency_t50_s_p0`; sweep and ablation plots use
`latency_rmean_s_p0`; tables show `latency_rmean_s_p0` next to the delivered-only `latency_median_s_p0`.
Report the censoring-aware metrics as the headline latency, not the delivered-only median.

**Checks** (`sim/mesh/README.md`, "Sanity checks"; there is no automatic sanity file, so check by hand and report):
- Every experiment's `raw.csv` contains the metrics `latency_rmean_s`, `latency_rmean_s_p0`, `latency_t50_s`,
  `latency_t50_s_p0` (and `latency_t50_censored*`). If they are missing, the run used an old simulator; rerun
  with `--force` after checking `git log`.
- For each experiment, `tests_<exp>.csv` has rows for `latency_rmean_s_p0` and `latency_t50_s_p0`.
- `main`: `direct` has the fewest transmissions; `epidemic` the most; `spray_wait` and `resqnet` far fewer
  transmissions per delivered bundle than `epidemic`.
- `n_gateways`: delivery rises with the number of gateways for every protocol.
- `duplicate_deliveries` > 0 only with several gateways; `delivered <= created` always.
- `ack_removed` is 0 in `resqnet-no_acks`. For `resqnet`, `drops_evicted_p0` > 0 only if a store is full of P0 bundles.
- `legacy_oracle`: the `-oracle` variants of epidemic and spray_wait make more transmissions than the fair versions.
- Every expected experiment folder exists, and `README_generated.md` run counts match `--list`.

### 6.2 ONE simulator (`sos-mesh-research`)

Linux/macOS use `run_batch.sh`. Windows uses
`powershell -ExecutionPolicy Bypass -File sos-mesh-research\run_batch.ps1` with `-Experiments`, `-Protocols`,
`-Runs`, `-Jobs`, `-Xmx`, `-Force`, `-DryRun`, `-List`, `-NoCompile`, `-CompileOnly`. Outputs go to
`results/paper-mesh/one/<experiment>/runs/<method>/run<NNN>/` and `results/paper-mesh/one/batch.log`.

**6.2.1 Compile only** (done in 3.7):
```bash
sos-mesh-research/run_batch.sh --compile-only
```

**6.2.2 Smoke run** (one run of `resqnet` on the crosscheck scenario):
```bash
sos-mesh-research/run_batch.sh --experiments crosscheck --protocols resqnet --runs 0
```
Checks (`sos-mesh-research/README.md` sections 7 and 8), in
`results/paper-mesh/one/crosscheck/runs/resqnet/run000/`:
- `batch.log` line says `ok`; the `*_ResQNetReport.txt` contains `meta,complete,1`;
- the `meta,seed` row equals the seed for run index 0 (crosscheck `MovementModel.rngSeed` array starts at `1`).
  This proves `-b i:i` and the run-index arrays work;
- `host` rows show 4 gateways;
- `run.log` shows no unexpected groups or interfaces;
- `dead_fraction` is 0 or close to it in the 1 h crosscheck.
Time this run. It is the basis for the estimates below.

**6.2.3 Crosscheck (all 8 methods, 20 seeds)**
```bash
sos-mesh-research/run_batch.sh --experiments crosscheck --jobs 8
python sos-mesh-research/one/parse_reports.py --experiments crosscheck
```
Check `results/paper-mesh/one/crosscheck/sanity.txt`: delivered never exceeds created; `MessageStatsReport`
and `ResQNetReport` created/delivered agree; listener relays equal router transmissions; the same number of
bundles is created for every method per seed. Note how often a method beats `epidemic` on delivery
(investigate only if often). By hand: `direct` has hop count 1 for every delivery; `resqnet` has no P0
evicted for a P1/P2. `results/paper-mesh/one/crosscheck/raw.csv` also contains `latency_rmean_s[_pk]` and
`latency_t50_s[_pk]`. The ONE parser computes them the same way as the Python simulator.

**6.2.4 Crosscheck comparison against the Python simulator** (needs `results/paper-mesh/python/crosscheck/raw.csv` from 6.1.5)
**Fix the equivalence margins before you look at any crosscheck result.** `crosscheck_compare.py` runs a
TOST equivalence test (Welch two one-sided t-tests) with margins stated in advance:
- `--abs-margin` (default `0.05`): absolute margin for ratio metrics (`delivery_ratio*`,
  `buffer_occupancy_frac`, `dead_fraction_end`);
- `--rel-margin` (default `0.10`, i.e. +-10 % of the Python mean): all other metrics.

Use the defaults. They are the margins in `sos-mesh-research/README.md` section 5. Write them in the report
**before** opening `compare.md`. Do not rerun with different margins after seeing the output; if you think
the margins are wrong, ask the user. The command (with the defaults spelled out so the log records them):
```bash
uv run --project research python sos-mesh-research/one/crosscheck_compare.py \
  --python results/paper-mesh/python/crosscheck/raw.csv \
  --one results/paper-mesh/one/crosscheck/raw.csv \
  --abs-margin 0.05 --rel-margin 0.10 \
  --out results/paper-mesh/crosscheck_compare
```
Outputs in `results/paper-mesh/crosscheck_compare/`:
- `compare.csv`, `compare.md`, `compare.tex`: per method and metric, both means with 95 % bootstrap CIs, the
  ONE - Python difference, CI overlap, Mann-Whitney U p, the margin (`eq_margin`), `tost_p`, and
  `equivalent` (= TOST p < 0.05). `compare.md` states "equivalent within the margin (TOST) in N of M".
- `ranking.csv`: per metric, Kendall's tau between the two simulators' orderings of the methods by mean
  (`metric, n_methods, kendall_tau, p`). This is the "same ranking" evidence.

The script prints `... CIs overlap in X, TOST-equivalent in N` at the end. **Report:** the margins, the
`equivalent` count (N of M) and the list of non-equivalent (method, metric) pairs, and every `kendall_tau`
with its `p` from `ranking.csv`. CI overlap and a non-significant Mann-Whitney test are **not** evidence of
agreement (script docstring); do not report them as such. Only methods present in both are compared (Python
crosscheck: epidemic, spray_wait, prophet, maxprop, direct, resqnet). Expectation (script docstring):
agreement "in trend and roughly in level, not exactly". Known modelling differences are in
`sos-mesh-research/README.md` section 9; do not "fix" them.

**6.2.5 Other scenarios and sweeps**

Mumbai: before running it, set `MovementModel.worldSize` in `sos-mesh-research/one/settings/scenarios/mumbai.txt`
to at least the map extent printed in 6.1.4, rounded up (placeholder `10000, 10000`; ONE refuses a map larger
than the world). This is the one settings edit the README asks for. Commit it on its own, with the printed
extent in the message.

```bash
sos-mesh-research/run_batch.sh --experiments helsinki,mumbai --jobs 8
sos-mesh-research/run_batch.sh --experiments sweep_nodes,sweep_range,sweep_gateways,sweep_load,sweep_buffer --jobs 8
sos-mesh-research/run_batch.sh --experiments ablation_crosscheck,ablation_helsinki --jobs 8
# or everything at once (already-complete runs are skipped):
sos-mesh-research/run_batch.sh --jobs 8
```
Keep `--xmx` (default 2g) times `--jobs` below the machine's RAM. Failed runs are logged as `FAIL` in
`batch.log`. Rerunning retries only incomplete runs.

Sweeps (generated settings in `one/settings/sweeps/`; do not regenerate them with `gen_settings.py`). They use
exactly the Python simulator's sweep values, with 10 seeds per value, so **50 runs per protocol per sweep**
(8 protocols, 400 runs per sweep). Run index r uses value index r // 10 and seed (r mod 10) + 1:

| Experiment | Values |
|---|---|
| `sweep_nodes` | n_nodes 60, 120, 240, 360, 480 |
| `sweep_range` | 20, 30, 45, 60, 90 m |
| `sweep_gateways` | 1, 2, 4, 8, 16 gateways (ONE keeps 116 walkers, so the total node count grows with the gateway count) |
| `sweep_load` | 30, 60, 120, 240, 480 bundles |
| `sweep_buffer` | 10, 20, 50, 100, 200 bundles (240-bundle load) |

Check with `sos-mesh-research/run_batch.sh --list` that each sweep shows `runs/protocol=50`. The ONE sweeps
run on the crosscheck world while the Python sweeps start from the Python default world, so compare
trends, not absolute values (README section 4). Ablation runs are reported as methods
`resqnet-no_<switch>` (the settings files keep the `resqnet_no_<switch>.txt` names), the same names as the
Python simulator's ablations.

Runtime estimates (`sos-mesh-research/README.md` section 4, "estimates only, not measured"; 1 job):

| Experiment | Runs | Per run | Total, 1 job |
|---|---|---|---|
| crosscheck | 160 | 5-30 s | 15-80 min |
| each sweep | 400 (8 protocols x 5 values x 10 seeds) | 5-60 s (480 nodes slowest) | 0.5-4 h |
| helsinki | 80 | 1-5 min | 1.5-7 h |
| mumbai | 80 | 2-10 min | 3-13 h |
| ablation_crosscheck / ablation_helsinki | 180 / 90 | as crosscheck / helsinki | 15-90 min / 1.5-8 h |

`--jobs` divides wall time almost linearly. Replace these with measured times in the report.

**6.2.6 Parse all reports**
```bash
python sos-mesh-research/one/parse_reports.py                       # all experiments
```
Writes per experiment `raw.csv`, `latencies.csv`, `runs.csv`, `sanity.txt`. Read every `sanity.txt`. Check
that every `raw.csv` contains `latency_rmean_s`, `latency_rmean_s_p0`, `latency_t50_s` and `latency_t50_s_p0`,
and that ablation experiments list methods `resqnet-no_<switch>`. Note the
documented difference (README section 9): ONE does not count a transfer refused for a full store as a
transmission, while Python does. This matters in `sweep_buffer` and congestion-like settings, not in
`crosscheck`.

**6.2.7 Crosscheck comparison (final)**: rerun the command from 6.2.4, with the **same** margins, after all
runs are parsed, so the reported comparison uses the final files. Optionally, analyse the ONE results with the same analysis code:
`uv run --project research python sim/mesh/analyze.py --root results/paper-mesh/one --out results/paper-mesh/analysis-one`
(`--root`/`--out` from `analyze.py` argparse; the metric names are identical per the ONE README).

---

## 7. Real-phone field trial (2-10 Android phones)

Source: `sos-mesh-app/README.md` ("Register a phone", "Field trials", "Field log"), `backend/routes/sos_mesh.py`,
`sim/mesh/analyze_field_logs.py`, `docs/SOS_MESH_PROTOCOL_V2.md` section 9. Do this only if the user has
provided phones and people. Get the user's go-ahead before the first session.

### 7.1 Backend and gateway credentials (TEST backend only)

**Use a TEST backend with a throwaway DB, never a production one. P0 messages (real SOS presses and the
"5 × P0" test traffic) create real incidents through the normal ingestion path.** Run the dispatch worker
only if you want to observe dispatch; otherwise leave it off so no responder accounts get assignments.

1. Start the API on the machine the phones can reach (same LAN). `app.py` listens on `HOST` (default
   `0.0.0.0`), port 5000:
   ```bash
   cd backend
   uv run python app.py
   ```
2. Log in as a dispatcher or admin (see 4.11) and register each **gateway** phone (only phones that should
   upload need credentials; phones without them relay over BLE but never act as gateways, even when online):
   ```
   curl -X POST https://<host>/api/mesh/devices -H "Authorization: Bearer <staff token>" \
        -H "Content-Type: application/json" -d '{"device_id": "phone-07", "name": "Field phone 7"}'
   # -> {"success": true, "device_id": "phone-07", "secret": "<secret>"}
   ```
   (Use `http://<LAN-IP>:5000/api/...` for the LAN test backend.) The secret is shown once. Keep the JSON
   response for step 7.2.4.
3. Pre-check the gateway path with the simulator (from `scripts/mesh_gateway_sim.py`):
   ```bash
   RESQNET_API_URL=http://<LAN-IP>:5000/api MESH_DEVICE_ID=<id> MESH_DEVICE_SECRET=<secret> \
       uv run --project backend python scripts/mesh_gateway_sim.py --n 20
   ```
   Pass: exit code 0 (the idempotency replay ACKs every bundle as `duplicate`). Use a separate device id for
   this, not a phone's.

### 7.2 Install and configure the phones

1. Build with the backend's LAN URL baked in (debug builds allow plain `http://`):
   ```bash
   cd sos-mesh-app
   ./gradlew :app:assembleDebug -PresqnetApi=http://<LAN-IP>:5000/api
   adb install -r app/build/outputs/apk/debug/app-debug.apk      # per phone
   ```
2. Install the **same build** on every phone; use several manufacturers if possible. Record model and Android
   version per phone.
3. Grant permissions: Android 12+: Nearby devices (`BLUETOOTH_SCAN`, `BLUETOOTH_ADVERTISE`, `BLUETOOTH_CONNECT`).
   Android 8-11: location (required for BLE scans) with location services on. Location (optional, SOS
   position) and notifications (13+). Turn off battery optimisation for the app (Xiaomi, Huawei and some
   Samsung modes kill background BLE). Turn on automatic date and time: wake windows are aligned to the
   wall clock, and uploads fail with HTTP 401 if the clock is outside the backend's allowed skew.
4. Gateway phones: Settings > Gateway credentials > paste the JSON response from 7.1 step 2 (or
   `phone-07:<secret>`). Settings > Backend API: confirm the URL (the app appends `/mesh/sync`).
5. Every phone: Settings > Field-trial mode **ON**.

### 7.3 Sessions and protocol order

Three scenarios (sessions). Each session runs each of the four protocols. The app's Settings > Forwarding
protocol offers `resqnet`, `epidemic`, `spray_wait`, `flood_hop` (mesh-core `Protocol.RESQNET`, `EPIDEMIC`,
`SPRAY_WAIT`, `FLOOD_HOP`). Keep all ablation switches **on** (defaults) unless the user asks for ablation runs.

| Session | Layout | Protocol order (balanced Latin square row) |
|---|---|---|
| S1 static grid | phones placed at fixed points so that each phone sees only some others (check the Peers screen; record the spacing); gateway(s) inside the grid | RESQNET, EPIDEMIC, FLOOD_HOP, SPRAY_WAIT |
| S2 walking corridor | phones carried by people walking a line/loop at normal pace; gateway at one end | EPIDEMIC, SPRAY_WAIT, RESQNET, FLOOD_HOP |
| S3 edge gateway | exactly one gateway with internet at an edge of the area; the others spread out away from it | SPRAY_WAIT, FLOOD_HOP, EPIDEMIC, RESQNET |
| (repeat block, if time allows) | repeat any session with the 4th row | FLOOD_HOP, RESQNET, SPRAY_WAIT, EPIDEMIC |

In these four rows each protocol appears once in each position, and each protocol follows every other
protocol exactly once. Write down the order actually used.

### 7.4 Procedure for each run (one protocol within a session)

Decide these **before** the first session and keep them identical for every run: duration D (from first
traffic to log export), which phones originate traffic, and how many messages each sends.

1. On every phone: Settings > Reset between trials > **Clear mesh data**.
2. On every phone: set the **same** protocol (Settings > Forwarding protocol).
3. On every phone: set the session label, then tap "Set label". Format:
   `<session>-b<block>-<protocol>-<N>ph`, e.g. `s1-b1-resqnet-6ph`. This becomes `session=<label>` in the
   logs; the analyser's unit of analysis is (session, protocol).
4. Check Field-trial mode is ON, the relay is running (notification visible; the Home screen shows no
   "Relay: ..." error), and Bluetooth is on. Keep
   screens on if a phone never sees peers (some chipsets ignore hardware scan filters with the screen off).
5. Gateways: keep them offline until the scenario says so, or keep them at their place with internet.
6. Start the clock. Generate traffic on the chosen origin phones: Settings > Field-trial mode > test traffic
   ("5 × P0", "10 × P1", "10 × P2") and/or real SOS presses. Record the number of messages per priority per
   phone and the start time.
7. Run the scenario for duration D. Record start and end times, weather/environment, and anything unusual
   (phone died, app killed, person left the area).
8. Export logs from **every** phone: Settings > Export logs (share sheet). The file is
   `files/fieldlogs/<session>_<nodeTag>.csv` with columns
   `ts_ms,node,event,peer,msg_id,priority,bytes,rssi,battery,protocol,detail`. Put all files of the trial in
   one folder, e.g. `field-logs/<date>/`, outside git.
9. After exporting, optionally Settings > Delete logs, then go to the next protocol (step 1).

Session sheet (fill one per run): session, block, protocol, label, phones (id, model, Android version,
gateway yes/no), origin phones and messages per priority, D, start/end time, spacing or route, notes.

### 7.5 Analysis

```bash
python -m sim.mesh.analyze_field_logs field-logs/<date> --out results/paper-mesh/field
uv run --project research python -m sim.mesh.analyze_field_logs field-logs/<date> --out results/paper-mesh/field --plots   # adds PDFs
```
Options from argparse: `--clock-offsets offsets.json` (JSON `{"node": offset_ms}` added to `ts_ms`; phones
are not synchronised, and negative latencies are counted in `latency_negative_count`), `--session-gap-s`
(default 1800), `--rssi-at-1m` (default -59), `--path-loss-exp` (default 2.5), `--match-window-s` (default
60, see below). Outputs: `metrics.csv`, `distributions.csv`, `peer_map.csv`, `field_params.json`,
`summary.md` (+ `plots/*.pdf`).

**Peer identity resolution** (`sim/mesh/README.md`, "Peer identity in phone logs"). A phone names a peer by
node id only after it has read that peer's HELLO. Before that the peer is `tag:<6 hex>` (advertisement node
tag). Bundles received on the GATT server are labelled `addr:<mac>`, because Android connects from a
different random address than it advertises with. Before computing anything, the analyser rewrites:
- `tag:` to the node id whose tag (first 3 bytes of SHA-256(node id)) matches (also `node=` in `contact_end`
  detail). Tags shared by two ids stay unresolved.
- `addr:` seen by observer R to node S if S logged a `sent` of the same msg_id to R within `--match-window-s`
  (evidence `sent_match`), else if S is the only node with a successful `hello` naming R in that window
  (`hello_window`). Conflicting `sent` matches leave the address unresolved.

`peer_map.csv` (columns `observer, label, node, evidence`) lists every mapping that was made and its
evidence. The **unresolved** counts are in the notes of `summary.md`, in the line "Peer labels (best effort,
see peer_map.csv): tag: rows resolved X, unresolved Y; addr: rows resolved X, unresolved Y" (plus any
addresses left ambiguous). Check `peer_map.csv` and that line, and report both unresolved counts and the
split of `evidence` values. Clock skew larger than the window loses `addr:` matches. If the unresolved count
is high, measure the per-phone clock offsets and rerun with `--clock-offsets`. Do not widen
`--match-window-s` without saying so in the report.

Check: every (session, protocol) of the session sheets appears in `metrics.csv`; the created counts match
the sheets; `delivered_unknown_origin` and `contacts_unclosed` are small; no unknown-event warnings.

App behaviour to expect in the logs (`sos-mesh-app/README.md`, "One contact"):
- The gateway score is updated from the peer's **advertisement** at the start of a radio contact if the
  advert has the gateway flag or a non-zero score, even with no connection. `contact_start` detail carries
  `peer_gw_score` and `score_updated`. Near a gateway, phones that carry nothing should show score updates.
- A phone that holds nothing still opens one **ACK-only** session per radio contact (to a gateway or to a
  non-LOW_BATTERY peer that advertises bundles; never with `acks` off or while it is LOW_BATTERY). These
  appear as `hello`/`ack_merged` rows with no `sent` rows.

Re-run the Python simulator with the fitted parameters (`ble_range`, `link_capacity`; they never override a
value an experiment pins or sweeps):
```bash
python -m sim.mesh.run_experiments -e main --field-params results/paper-mesh/field/field_params.json
uv run --project research python sim/mesh/analyze.py
```
Output goes to `results/paper-mesh/python/main-field/`. ONE has no `--field-params` equivalent (nothing in
`sos-mesh-research` reads `field_params.json`). Do not edit ONE settings to mimic it without asking.

### 7.6 Ethics and safety

- Get the user's confirmation that the trial has whatever institutional ethics approval it needs, and get
  informed consent from every participant who carries a phone. Logs contain timestamps, RSSI and battery;
  SOS bundles contain GPS positions. Treat them as personal data, keep them off git, and share them only as the user directs.
- TEST backend only. Make sure no real responder or emergency service is wired to it. Delete the test
  incidents afterwards, or drop the throwaway DB.
- The app is a research prototype and not certified for emergency use. Participants must not rely on it,
  and must not use it to report a real emergency during the trial. Their normal emergency calling must stay usable.
- Walking sessions: choose safe routes away from traffic. Do not ask participants to look at screens while walking.
- Avoid places where visible "SOS" activity could alarm the public. Brief participants on what to say if asked.
- Stop the trial if a participant feels unsafe, and in bad weather.

---

## 8. What to send back

Use this template. Fill every field; write "not run" plus the reason where something did not run. No number
may appear that is not in a file produced on this machine.

```
# ResQNet test-machine report

## Environment
- OS / CPU / RAM / GPU:
- git branch, HEAD commit at start, HEAD commit at end:
- Python (per env: backend, module2, ml, research), uv, Node, npm, JDK, Gradle, Android SDK / build-tools,
  emulator image, phones (model, Android version), Docker:
- ONE commit (git -C sos-mesh-research/sim rev-parse HEAD):

## Test suites (passed / failed / skipped, duration)
| Suite | Command | Passed | Failed | Skipped | Notes |
| backend pytest | uv run pytest | | | | |
| backend coverage gate (60 %) | ... --cov-fail-under=60 | | | | coverage % |
| backend ruff + gen_states_ts --check | | | | | |
| module2 pytest (all) | uv run pytest -q | | | | |
| module2 new tests (invariants, mcfp, train keys, eval metrics, baselines, exact MIP) | | | | | |
| worker vs real allocator | tests/test_worker_module2.py | | | | |
| research/test_stats.py | | | | | |
| ml pytest + ruff | | | | | |
| sim/mesh pytest | | | | | |
| mesh-core gradle test | | | | | |
| app testDebugUnitTest | | | | | |
| app assembleDebug (incl. Room/KSP) | | | | | APK path |
| app connectedDebugAndroidTest | | | | | device |
| dashboard tsc + build | | | | | |
| PWA tsc + build | | | | | |
| PWA offline e2e (run_e2e.sh) | | | | | |
| DB migration test | | | | | |
| docker compose (optional) | | | | | |
| e2e dispatch smoke (4.11) | | | | | allocator line from worker log |
| ONE compile | | | | | |

## Fix commits
| Commit | Component | What was wrong | What changed |

## Allocation experiments
- train.py --quick: manifest path, validated, domains
- train.py full: wall time, validated, domains, git_commit, git_dirty
- Per experiment (smoke, main, ablation, sensitivity_lambda, sensitivity_weights, road_closures, surge,
  optimality_gap, neural, scaling): wall time, workers, paths to raw.csv, skipped.csv, summary.csv,
  tests.csv, sanity.json, tables/, figures/; every sanity check with ok/FAIL and its detail string
- Manual checks from 5.4: result of each

## Mesh experiments, Python
- smoke, legacy check (True/False), map build (extent printed, segment count from mumbai.wkt.json)
- per experiment (incl. sensitivity_p0_awake): wall time, cpu_s_this_invocation, path to raw.csv /
  latencies.csv / run_info.json, missing runs
- latency_rmean_s* and latency_t50_s* present in every raw.csv (yes/no per experiment)
- analysis outputs: results/paper-mesh/analysis/ (list summary_*.csv, tests_*.csv, figures)
- manual sanity checks from 6.1.6: result of each

## Mesh experiments, ONE
- smoke checks (seed row, 4 gateways, complete row, run time)
- per experiment: runs ok / FAIL from batch.log, wall time, raw.csv path, sanity.txt content summary
- mumbai worldSize used
- sweeps: runs/protocol per sweep from --list (expected 50); ablation method names seen (resqnet-no_<switch>)
- latency_rmean_s* and latency_t50_s* present in every raw.csv (yes/no per experiment)
- crosscheck agreement: margins used (--abs-margin, --rel-margin), stated before looking;
  TOST `equivalent` count (N of M) and the non-equivalent (method, metric) pairs;
  ranking.csv: kendall_tau and p per metric; paths to compare.md and ranking.csv

## Field trial
- sessions run (session sheet per run), phones, protocol order used
- paths: log folder (not in git), results/paper-mesh/field/{metrics.csv,distributions.csv,peer_map.csv,field_params.json,summary.md}
- peer resolution: tag: and addr: rows resolved / unresolved (summary.md notes), ambiguous addresses,
  evidence split in peer_map.csv, --match-window-s and --clock-offsets used
- field-params rerun: results/paper-mesh/python/main-field/ path
- problems: phones that never saw peers, upload 401s, killed services

## Generated files not committed
(results/, weights/, mumbai.wkt, app/schemas, research/uv.lock, ...)

## Anomalies
Anything unexpected: failed sanity checks, skipped/timed-out tasks, warnings, differences between sources,
results that contradict the README's expectations, measured runtimes far from the estimates, and every
step that was skipped and why.
```

---

## 9. Troubleshooting (known risks from the component READMEs and configs)

**Python environments**
- `uv sync --frozen` / `uv sync` in `resqnet-module2` complains the lock is out of date: run `uv lock` (3.2).
- torch on Windows fails with a DLL load error: install the Visual C++ 2015-2022 Redistributable (x64).
- Backend PyAudio build fails on Linux: `sudo apt-get install -y portaudio19-dev` (CI).
- `sim/mesh` tests run in the backend env fail on PyAudio: use the CI command (4.5), which needs no project env.
- `python -m sim.mesh...` fails with import errors: run from `$REPO` (the module path is `sim.mesh`).

**Allocation pipeline**
- Every `resqnet*` task errors and names missing arguments: `solve_rounds` lacks the v2 keyword arguments
  (`use_slots`, `use_synergy`, `mcfp_guidance`, `personnel_regions`, `incident_regions`,
  `refresh_neural_each_round`). Report it.
- `resqnet_neural` always skipped: the manifest does not validate the domain (expected if the gate failed).
  The reason is in `skipped.csv`. Never substitute another method.
- `run.py` refuses to run: `raw.csv` exists (use `--resume`), or the config hash changed (move the old directory away).
- Timeouts (`timeout_s` 300-1800 s per task) are logged in `skipped.csv` and fail `skipped_or_failed`.
  Rerun with `--resume --retry-timeouts`; do not raise `timeout_s` without asking.
- 150x150 and 400x400 `resqnet` tasks are slow (Python loops in `solve_rounds`). This is expected.
- `scaling` with more than 1 worker distorts runtimes. `run.py` prints a NOTE if `--workers` differs from the config's recommendation.

**Python mesh simulator**
- `mobility` skipped: `sim/maps/mumbai.wkt` missing; build it (6.1.4).
- Exit code 1: a run is missing; rerun the same command (completed shards are skipped).
- `raw.csv` has no `latency_rmean_s*` / `latency_t50_s*`: the shards came from a simulator older than the
  censoring-aware latency commit. Rerun that experiment with `--force`.

**ONE**
- Compile errors in `one/`: see 4.13. ONE's own `compile.sh`/`compile.bat` pass `-extdirs`, which JDK 9+
  rejects; the batch scripts do not use them.
- `ONE not found at ...`: clone into `sos-mesh-research/sim` (3.7). `javac not found`: install JDK 17 or 21.
- Mumbai runs fail at map load: `MovementModel.worldSize` smaller than the map extent (6.2.5).
- Runs show `meta,seed` not matching the run index: the `-b i:i` / run-index array assumption is wrong. Stop and report.
- Out of memory with many jobs: lower `--jobs` or raise `--xmx` within RAM.
- `transmissions` differ between ONE and Python when stores fill (README section 9). This is expected and documented.
- A sweep shows `runs/protocol` other than 50 in `--list`: the sweep settings are stale. Do not regenerate them;
  check `git log -- sos-mesh-research/one/settings/sweeps` and report.

**Android**
- `:app` tasks not found: no SDK configured (`local.properties` `sdk.dir`, `ANDROID_HOME` or `ANDROID_SDK_ROOT`).
  CI deliberately blanks `ANDROID_HOME` for its mesh-core job.
- Gradle fails to start or reports an unsupported class file version: JDK newer than 21. Point `JAVA_HOME` to 17 or 21.
- First build errors: expected (never built). Check the Room/KSP items in 4.7 first.
- `connectedDebugAndroidTest` finds no device: `adb devices` must list one in state `device`.
- Phones never see each other: screen off on chipsets that ignore hardware scan filters (keep screens on), or
  battery optimisation (Xiaomi, Huawei, some Samsung modes): exclude the app; on Android 8-11, location must be on.
- Gateway uploads fail with 401: phone clock outside the allowed skew, or wrong id/secret. Release builds need `https://`.
- The relay stops right after starting and the Home screen shows "Relay: ...": Android refused every
  `startForeground` variant (README "Known limitations"); usually missing permissions. Grant them and restart.
- Many `addr:` peers unresolved in `summary.md`: phone clocks differ by more than `--match-window-s`. Use
  `--clock-offsets`.
- No uploads at all: gateway mode needs validated internet **and** credentials.

**Web**
- Playwright fails to launch: run `npx playwright install --with-deps chromium` in `field-responder-ui`.
- `run_e2e.sh` hangs or fails: ports 5055/3105 busy, or `curl` missing; read `api.log`, `build.log`, `pwa.log`
  in its temp folder.
- `gen_states_ts.py --check` fails: `backend/domain/states.py` changed without regenerating the TS enums.
  Regenerate them with `uv run --project backend python scripts/gen_states_ts.py` (from `$REPO`; the
  script's docstring), commit, and report.

**CI**
- `.github/workflows/ci.yml` runs on pushes to `main` and on pull requests only, so pushes to `integration`
  do not trigger it. The local runs in section 4 replace CI.

**Docker**
- The images have never been built. The first `docker compose up --build` may fail on Dockerfile details;
  report them. OSRM routing is optional (profile `routing`, see `docs/DEPLOYMENT.md`).

---

## 10. Caveats to carry into the report (interpretation, not bugs to fix)

These came out of the code reviews. Do not "fix" them. Report the numbers that let the user address them.

**Allocation paper**
- J is partly built from the same pair score ResQNet optimises. Report `slot_fill`, `unserved_critical`,
  `dist_mean` and `opt_gap_pct` next to J. Holm correction runs within the confirmatory family (these five
  metrics), separately from the exploratory ones (`family` column in `tests.csv`).
- The neural gate is hard to pass. If `resqnet_neural` is skipped, the `neural` experiment still reports
  `resqnet_neural_ungated` (meta `neural_gate_passed`). Report it as the ungated checkpoint, not as a
  validated scorer.
- `legacy_v1_neural` approximates v1; it is not an exact v1 reproduction. The frozen v1 numbers are only in
  `results/v1-preregistered/`.
- `scaling` runtimes compare implementations (Python loops vs HiGHS), not algorithms.
- In `sensitivity_weights`, the W_DIST = W_ROLE = 0 corner is degenerate: the pair score loses its distance
  and role terms. Report how methods behave there; do not drop it.

**Mesh paper**
- Latency: use the censoring-aware metrics (6.1.6) as the headline latency.
- `sensitivity_p0_awake` vs `main` shows how much of each protocol's energy comes from the shared "P0
  carriers stay awake" rule. Report the energy columns of both side by side.
- Python vs ONE differ in documented details (`sos-mesh-research/README.md` deviations 14-16, section 9):
  ACK merge timing, link turn-taking, MaxProp path rule, counting of refused transfers. Agreement claims rest
  on TOST equivalence and Kendall tau (6.2.7), not on CI overlap.
- Baselines are simplified for a single "any gateway" destination (MaxProp without meeting-probability
  vectors, PRoPHET with the spec's score parameters).
- `lifetime_10_s` is right-censored in most 1 h runs (`lifetime_10_censored`). Report the censored fraction;
  Wilcoxon on it is mostly ties.
