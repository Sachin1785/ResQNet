# ResQNet backend

Flask + Flask-SocketIO API (gevent) and the AI dispatch worker. Architecture and data flow:
[../docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md).

```bash
cp .env.example .env     # SECRET_KEY at minimum
uv sync
uv run python app.py     # :5000 (REST under /api, Socket.IO on the same port)
uv run pytest            # tests (temp DB, no network)
uv run ruff check .
```

## Layout

| Path | Contents |
|---|---|
| `app.py`, `wsgi.py`, `sockets.py` | app factory, gunicorn entry point, authenticated Socket.IO handlers |
| `config.py`, `.env.example` | every setting, overridable by environment variable |
| `database.py` | schema v2, versioned migrations (`init_db()` upgrades legacy DBs), seeding |
| `auth/` | JWT (`security.py`), route guards and role groups (`decorators.py`), device auth (`devices.py`) |
| `services/ingest.py` | the single report ingestion path (idempotency, dedup, escalation, events) |
| `services/trust.py` | trust state + dispatchable flag (pure policy function) |
| `services/assignments.py` | dispatch lifecycle and personnel status mapping |
| `services/jobs.py`, `services/verification.py` | DB job queue and the photo verification pipeline |
| `services/realtime.py` | Socket.IO emit helper (in-process, Redis, or `/internal/emit`) |
| `services/geocode.py`, `services/geofence.py`, `services/serialize.py` | Nominatim, server-side geofences, PII stripping + signed upload URLs |
| `ai/` | matcher adapter, recapture/recycled-image checks, claim templates |
| `dispatch/` | torch-free slot table and greedy fallback allocator |
| `ai_dispatch_worker.py` | dispatch daemon (run from `resqnet-module2`'s environment for the full allocator) |
| `routes/` | REST blueprints |
| `tests/` | pytest suite (`test_worker_module2.py` runs only where torch is installed) |

## Roles

`citizen` (self-registered), `responder` (created by an admin), `dispatcher`, `admin`.
`tests/test_rbac_matrix.py` asserts every route is guarded or explicitly public and enforces the matrix.

## Main endpoints

Auth: `POST /api/auth/{login,refresh,register,logout,change-password}`, `GET /api/auth/me`.
Incidents: `GET/POST /api/incidents`, `GET/PUT /api/incidents/<id>`, `POST .../assign`, `.../upload`,
`.../resolve`, `.../trust`, `GET /api/incidents/review-queue`, `GET .../verifications`.
Lifecycle: `GET /api/assignments`, `POST /api/assignments/<id>/{accept,decline,en-route,on-scene,complete,cancel}`.
Channels: `POST /api/sms/webhook`, `POST /api/mesh/sync`, `POST /api/sosmesh`, `POST /api/iot/stream`,
`POST /api/voice-bot/{chat,finalize}`. Ops: `/health`, `/api/ai/{health,version,audit}`,
`/api/analytics/{dashboard,heatmap,incidents/<id>/timings,...}`.
