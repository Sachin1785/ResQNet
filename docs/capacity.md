# Capacity and load test results

Measured 2026-12-04 with `loadtest/run_load.py` against one API process (`python app.py`, gevent,
SQLite WAL, rate limiting off) and the load generator on the same Windows 11 laptop. Raw JSON:
`loadtest/results/` (git-ignored; re-run to regenerate).

```bash
RESQNET_API_URL=http://127.0.0.1:5055/api ADMIN_PASSWORD=... \
  uv run --project backend python loadtest/run_load.py --reports 500 --concurrency 20 --storm 50 --units 100
```

## Results

| Scenario | Load | Result |
|---|---|---|
| Report burst | 500 reports, 20 concurrent citizens, random Mumbai locations | 116 req/s, p50 169 ms, p95 208 ms, p99 214 ms, **0** `database is locked`, 0 errors |
| Duplicate storm | 50 simultaneous reports at the same spot | **1** incident created, `report_count` 50, p95 378 ms, 0 lock errors |
| GPS swarm (WebSocket) | 100 responders sending `location_update` every **1 s** for 30 s (10x the real 10 s pulse) | 78 updates/s, ack p50 7 ms, p95 147 ms, 0 errors |
| Mesh sync | 1,000 signed bundles in batches of 100 (`scripts/mesh_gateway_sim.py`) | 67 bundles/s first pass (913 stored, 87 merged); replay: all 1,000 `duplicate` |
| Live latency | dispatcher-created incident -> `incident_created` on a dashboard socket | 30 ms |

## Findings that changed the code

1. **GPS fan-out was O(units^2).** Every position went to every responder; at 100 units ack latency
   was p50 1.3 s and the swarm stalled. Positions now go to dispatch and the unit's incident room
   only, and geofence/proximity data is cached for 5 s: p50 1.3 s -> 7 ms, throughput 32 -> 78 updates/s.
2. **Proximity alert flood.** A new unit near hundreds of critical incidents received hundreds of
   alerts in one burst, which broke polling clients. Now capped at the 3 nearest per update.
3. **Polling transport** tops out around 50 concurrent Python test clients on one machine (client-side
   thread limits); browsers use WebSocket, which is what the GPS numbers above measure.

## What this means for the SQLite decision (R-3.5)

The demo target (one city district, tens of responders, bursts of hundreds of reports) has roughly
10x headroom on one process. Move to PostgreSQL/PostGIS when any of these becomes true:

* more than one API process or host is needed (Socket.IO state then also needs `REDIS_URL`);
* sustained report writes above ~50/s, or any `database is locked` errors in the logs;
* the dispatch worker's transactions start delaying API writes (watch p95 of `POST /incidents`).

## Chaos checks (covered by automated tests)

| Failure | Behaviour | Test |
|---|---|---|
| Gemini timeouts / 5xx | job retried with exponential backoff, final attempt records `error`, incident stays `unverified` for a human | `test_transient_gemini_error_retries_then_records_error` |
| API restarts mid-job | jobs left `running` are re-queued after 5 min | `test_job_without_handler_goes_dead_and_stale_jobs_recover` |
| Worker process down | reports still ingested and visible; dispatch resumes when it restarts (state lives in the DB) | lifecycle tests run the worker per cycle |
| PWA loses network | report queued in IndexedDB, delivered exactly once on reconnect | `field-responder-ui/e2e/offline-report.spec.ts` |
| Routing server down | straight-line distance + bearing guidance | `lib/offline-map.ts` (manual) |

Not measured: multi-host deployment, real phones over cellular, sustained hour-long soak.
