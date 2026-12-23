"""Self-contained load / chaos test for the ResQNet API (no Locust needed).

Scenarios
  burst      N reports from C concurrent citizens at random Mumbai locations
  storm      D concurrent reports at the SAME spot (must collapse into one incident)
  gps        U responders sending location_update over Socket.IO every `--gps-interval` s

    RESQNET_API_URL=http://127.0.0.1:5000/api ADMIN_USER=admin ADMIN_PASSWORD=... \
        uv run --project backend python loadtest/run_load.py --reports 500 --concurrency 20 --units 50

Writes a JSON summary to loadtest/results/ and prints a Markdown table for docs/capacity.md.
Run it with RATELIMIT_ENABLED=0 on the server, otherwise the limiter is what you measure.
"""
import argparse
import json
import os
import random
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests
import socketio

API = os.getenv("RESQNET_API_URL", "http://127.0.0.1:5000/api").rstrip("/")
BASE = API[: -len("/api")]
TRANSPORT = os.getenv("LOAD_TRANSPORT", "websocket")  # websocket needs the server origin in CORS_ORIGINS
STORM = (18.9300, 72.8250)  # outside the burst and mesh-sim areas
ORIGIN = os.getenv("LOAD_ORIGIN", "http://localhost:3000")


def pct(values, p):
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(len(s) * p))] * 1000, 1)


def login(user, pw):
    r = requests.post(f"{API}/auth/login", json={"username": user, "password": pw}, timeout=30)
    r.raise_for_status()
    return r.json()


def make_citizens(n):
    tokens = []
    for _ in range(n):
        u = f"load-{uuid.uuid4().hex[:10]}"
        r = requests.post(f"{API}/auth/register", json={"username": u, "password": "Load-Pass-123", "name": u}, timeout=30)
        r.raise_for_status()
        tokens.append(r.json()["access_token"])
    return tokens


def report(session, token, lat, lng, itype):
    t0 = time.perf_counter()
    r = session.post(f"{API}/incidents", timeout=60, headers={"Authorization": f"Bearer {token}"},
                     json={"type": itype, "severity": "high", "lat": lat, "lng": lng, "title": "load test",
                           "client_id": uuid.uuid4().hex})
    return time.perf_counter() - t0, r.status_code, (r.json().get("error") if r.status_code >= 400 else None)


def run_reports(tokens, n, concurrency, same_spot=False):
    rng = random.Random(1)
    jobs = []
    for i in range(n):
        if same_spot:
            jobs.append((tokens[i % len(tokens)], STORM[0], STORM[1], "collapse"))
        else:
            jobs.append((tokens[i % len(tokens)], 19.07 + rng.uniform(-0.15, 0.15), 72.87 + rng.uniform(-0.1, 0.1),
                         rng.choice(["fire", "medical", "accident", "flood"])))
    local = threading.local()

    def work(job):
        if not hasattr(local, "s"):
            local.s = requests.Session()
        return report(local.s, *job)

    t0 = time.perf_counter()
    with ThreadPoolExecutor(concurrency) as pool:
        results = list(pool.map(work, jobs))
    wall = time.perf_counter() - t0
    lat = [r[0] for r in results]
    codes = {}
    for _, c, _ in results:
        codes[c] = codes.get(c, 0) + 1
    locked = sum(1 for r in results if r[2] and "locked" in str(r[2]).lower())
    return {"n": n, "concurrency": concurrency, "wall_s": round(wall, 2), "throughput_rps": round(n / wall, 1),
            "p50_ms": pct(lat, 0.5), "p95_ms": pct(lat, 0.95), "p99_ms": pct(lat, 0.99), "status_codes": codes,
            "db_locked_errors": locked}


def run_gps(admin_token, units, seconds, interval):
    """Create `units` responders, connect each over Socket.IO, send GPS on a timer, and time acks."""
    h = {"Authorization": f"Bearer {admin_token}"}
    creds = []
    for i in range(units):
        u = f"unit-{uuid.uuid4().hex[:8]}"
        r = requests.post(f"{API}/auth/register-responder", headers=h, timeout=30,
                          json={"username": u, "password": "Unit-Pass-123", "name": f"Unit {i}", "personnel_role": "Paramedic"})
        r.raise_for_status()
        creds.append(u)
    acks, errors, lock = [], [0], threading.Lock()
    stop = time.time() + seconds

    def unit(username):
        tok = login(username, "Unit-Pass-123")["access_token"]
        c = socketio.Client(reconnection=False)
        c.connect(BASE, auth={"token": tok}, transports=[TRANSPORT], headers={"Origin": ORIGIN} if TRANSPORT == "polling" else None, wait_timeout=10)
        rng = random.Random(username)
        lat, lng = 19.0 + rng.random() * 0.2, 72.8 + rng.random() * 0.1
        while time.time() < stop:
            lat += rng.uniform(-0.0005, 0.0005)
            t0 = time.perf_counter()
            try:
                res = c.call("location_update", {"lat": lat, "lng": lng}, timeout=10)
                with lock:
                    if res and res.get("ok"):
                        acks.append(time.perf_counter() - t0)
                    else:
                        errors[0] += 1
            except Exception:
                with lock:
                    errors[0] += 1
            time.sleep(interval)
        c.disconnect()

    threads = [threading.Thread(target=unit, args=(u,)) for u in creds]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.perf_counter() - t0
    return {"units": units, "seconds": seconds, "interval_s": interval, "updates": len(acks), "errors": errors[0],
            "updates_per_s": round(len(acks) / wall, 1), "ack_p50_ms": pct(acks, 0.5), "ack_p95_ms": pct(acks, 0.95)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reports", type=int, default=500)
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--storm", type=int, default=50)
    ap.add_argument("--units", type=int, default=50)
    ap.add_argument("--gps-seconds", type=int, default=30)
    ap.add_argument("--gps-interval", type=float, default=1.0)
    args = ap.parse_args()
    admin = login(os.getenv("ADMIN_USER", "admin"), os.environ["ADMIN_PASSWORD"])["access_token"]
    tokens = make_citizens(args.concurrency)
    summary = {"api": API, "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    summary["burst"] = run_reports(tokens, args.reports, args.concurrency)
    before = requests.get(f"{API}/incidents?type=collapse", headers={"Authorization": f"Bearer {admin}"}, timeout=30).json()["count"]
    summary["storm"] = run_reports(tokens, args.storm, args.storm, same_spot=True)
    after = requests.get(f"{API}/incidents?type=collapse", headers={"Authorization": f"Bearer {admin}"}, timeout=30).json()["incidents"]
    storm_incidents = [i for i in after if abs(i["lat"] - STORM[0]) < 1e-6]
    summary["storm"]["incidents_created"] = len(after) - before
    summary["storm"]["report_count"] = storm_incidents[0]["report_count"] if storm_incidents else None
    summary["gps"] = run_gps(admin, args.units, args.gps_seconds, args.gps_interval)
    os.makedirs(os.path.join(os.path.dirname(__file__), "results"), exist_ok=True)
    out = os.path.join(os.path.dirname(__file__), "results", f"load-{int(time.time())}.json")
    with open(out, "w") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps(summary, indent=2))
    print(f"\nsaved {out}")


if __name__ == "__main__":
    main()
