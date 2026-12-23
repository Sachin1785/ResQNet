"""Simulate a mesh gateway phone syncing DTN bundles to /api/mesh/sync.

Pushes N bundles (default 1000) in batches, then replays every batch to prove idempotency:
the second pass must ACK every bundle as `duplicate` and create no new incidents.

    # register a gateway as a dispatcher first (prints the secret once):
    #   POST /api/mesh/devices {"device_id": "gw-sim"}
    RESQNET_API_URL=http://127.0.0.1:5000/api MESH_DEVICE_ID=gw-sim MESH_DEVICE_SECRET=... \
        uv run --project backend python scripts/mesh_gateway_sim.py --n 1000

Exit code 0 only if the idempotency check passes.
"""
import argparse
import hashlib
import hmac
import json
import os
import random
import sys
import time
import uuid
from collections import Counter

import requests

TYPES = ["medical", "fire", "accident", "rescue", "flood", "collapse"]


def payload_hash(b):
    canonical = f"{b['msg_id']}|{float(b['lat']):.6f}|{float(b['lng']):.6f}|{b['type']}|{b['origin_ts']}"
    return hashlib.sha256(canonical.encode()).hexdigest()


def make_bundles(n, seed, center=(19.07, 72.87), spread=0.08):
    rng = random.Random(seed)
    bundles = []
    for _ in range(n):
        b = {
            "msg_id": str(uuid.UUID(int=rng.getrandbits(128))),
            "priority": rng.choices(["P0", "P1", "P2"], weights=[6, 3, 1])[0],
            "origin_ts": f"2026-12-04T{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:00Z",
            "lat": round(center[0] + rng.uniform(-spread, spread), 6),
            "lng": round(center[1] + rng.uniform(-spread, spread), 6),
            "type": rng.choice(TYPES),
            "hop_count": rng.randint(0, 6),
            "ttl": 5,
            "origin_device_id": f"phone-{rng.randint(1, 300)}",
            "text": "SOS via BLE mesh (simulated)",
        }
        b["payload_hash"] = payload_hash(b)
        bundles.append(b)
    return bundles


def post(api, device_id, secret, body):
    raw = json.dumps(body).encode()
    ts = int(time.time())
    sig = hmac.new(secret.encode(), str(ts).encode() + b"." + raw, hashlib.sha256).hexdigest()
    r = requests.post(f"{api}/mesh/sync", data=raw, timeout=60, headers={
        "Content-Type": "application/json", "X-Device-Id": device_id, "X-Timestamp": str(ts), "X-Signature": sig})
    r.raise_for_status()
    return r.json()["acks"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=1000)
    ap.add_argument("--batch", type=int, default=100)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    api = os.getenv("RESQNET_API_URL", "http://127.0.0.1:5000/api").rstrip("/")
    device_id, secret = os.getenv("MESH_DEVICE_ID", "gw-sim"), os.getenv("MESH_DEVICE_SECRET")
    if not secret:
        sys.exit("MESH_DEVICE_SECRET is required (register the gateway via POST /api/mesh/devices)")

    bundles = make_bundles(args.n, args.seed)
    batches = [bundles[i:i + args.batch] for i in range(0, len(bundles), args.batch)]
    first, t0 = Counter(), time.time()
    for batch in batches:
        first.update(a["status"] for a in post(api, device_id, secret, {"gateway_id": device_id, "bundles": batch}))
    t1 = time.time()
    second = Counter()
    for batch in batches:
        second.update(a["status"] for a in post(api, device_id, secret, {"gateway_id": device_id, "bundles": batch}))
    t2 = time.time()

    print(f"first pass  ({t1 - t0:.1f}s, {args.n / (t1 - t0):.0f} bundles/s): {dict(first)}")
    print(f"replay pass ({t2 - t1:.1f}s): {dict(second)}")
    ok = second == Counter({"duplicate": args.n - first.get("rejected", 0), **({"rejected": first["rejected"]} if first.get("rejected") else {})})
    print("IDEMPOTENT" if ok else "NOT IDEMPOTENT")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
