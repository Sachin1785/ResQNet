"""Measured allocation benchmark (replaces the placeholder table).

For synthetic Mumbai scenarios of increasing size it measures, over several seeds:
  * timing: score-matrix build, one Hungarian solve, full multi-round dispatch
  * quality: mean / p90 straight-line distance of assigned units, unfilled slots,
    Gini of mean distance across a 3x3 district grid (fairness)
for three allocators:
  greedy      backend/dispatch/fallback.py (nearest unit with role affinity)
  rounds      module2 solve_rounds with the analytic score
  rounds+nn   module2 solve_rounds with the trained neural pair scorer (if weights load)
and a paired Wilcoxon signed-rank test (rounds vs greedy) on mean distance.

    uv run python scripts/benchmark_allocation.py --seeds 10
Writes docs/BENCHMARK_RESULTS.md and docs/benchmark_results.json.
"""
import argparse
import json
import math
import os
import platform
import statistics
import sys
import time
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment
from scipy.stats import wilcoxon

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / "backend"))

from dispatch.fallback import GreedyFallbackAllocator  # noqa: E402  (backend, torch-free)
from dispatch.slots import open_slots, role_to_agency, target_team  # noqa: E402
from resqnet.core.dispatch_rounds import solve_rounds  # noqa: E402
from resqnet.core.scoring import analytic_pair_score  # noqa: E402

BBOX = (18.90, 72.78, 19.25, 72.98)
TYPES = ["fire", "medical", "accident", "natural_disaster", "other"]
SEVS = ["low", "medium", "high", "critical"]
ROLES = ["Fire Fighter", "Paramedic", "Police Officer"]


def haversine(a_lat, a_lng, b_lat, b_lng):
    r = 6371.0
    dlat, dlng = math.radians(b_lat - a_lat), math.radians(b_lng - a_lng)
    h = math.sin(dlat / 2) ** 2 + math.cos(math.radians(a_lat)) * math.cos(math.radians(b_lat)) * math.sin(dlng / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def scenario(n_inc, n_units, seed):
    rng = np.random.default_rng(seed)
    incidents = [
        {"id": i + 1, "type": str(rng.choice(TYPES)), "severity": str(rng.choice(SEVS, p=[0.2, 0.35, 0.3, 0.15])),
         "lat": float(rng.uniform(BBOX[0], BBOX[2])), "lng": float(rng.uniform(BBOX[1], BBOX[3])),
         "assigned_agencies": [], "created_at": f"2026-12-04T10:{i % 60:02d}:00Z"}
        for i in range(n_inc)
    ]
    units = []
    for j in range(n_units):
        role = ROLES[j % 3]
        units.append({"id": j + 1, "name": f"U{j}", "role": role, "agency": role_to_agency(role),
                      "lat": float(rng.uniform(BBOX[0], BBOX[2])), "lng": float(rng.uniform(BBOX[1], BBOX[3]))})
    return incidents, units


def score_fn(person, incident, _present):
    d = haversine(person["lat"], person["lng"], incident["lat"], incident["lng"])
    person.setdefault("_d_km", {})[incident["id"]] = d
    return analytic_pair_score(d, person["role"], incident["type"], incident["severity"])


def region(lat, lng):
    r = min(2, int((lat - BBOX[0]) / (BBOX[2] - BBOX[0]) * 3))
    c = min(2, int((lng - BBOX[1]) / (BBOX[3] - BBOX[1]) * 3))
    return r * 3 + c


def gini(values):
    v = sorted(x for x in values if x is not None)
    if not v or sum(v) == 0:
        return 0.0
    n = len(v)
    return (2 * sum((i + 1) * x for i, x in enumerate(v)) / (n * sum(v))) - (n + 1) / n


def quality(incidents, matches):
    dists = [haversine(m["personnel"]["lat"], m["personnel"]["lng"], m["incident"]["lat"], m["incident"]["lng"]) for m in matches]
    need = sum(sum(target_team(i["type"], i["severity"]).values()) for i in incidents)
    filled = {}
    for m in matches:
        filled.setdefault(m["incident"]["id"], []).append(m["personnel"]["agency"])
    unfilled = sum(sum(open_slots(target_team(i["type"], i["severity"]), filled.get(i["id"], [])).values()) for i in incidents)
    per_region = {}
    for m, d in zip(matches, dists):
        per_region.setdefault(region(m["incident"]["lat"], m["incident"]["lng"]), []).append(d)
    return {
        "mean_km": statistics.mean(dists) if dists else None,
        "p90_km": float(np.percentile(dists, 90)) if dists else None,
        "assigned": len(matches),
        "slots_needed": need,
        "unfilled_slots": unfilled,
        "gini_region_mean_km": gini([statistics.mean(v) for v in per_region.values()]),
    }


def load_neural():
    try:
        from resqnet.inference.neural_scorer import NeuralScorer

        return NeuralScorer.try_load(ROOT / "weights", domain="mixed")
    except Exception:
        return None


def run(sizes, seeds):
    neural = load_neural()
    results = []
    for n_inc, n_units in sizes:
        rows = {"greedy": [], "rounds": [], "rounds+nn": []}
        timing = {"matrix_ms": [], "hungarian_ms": [], "greedy_ms": [], "rounds_ms": [], "rounds_nn_ms": []}
        for seed in range(seeds):
            incidents, units = scenario(n_inc, n_units, seed)
            t0 = time.perf_counter()
            S = np.array([[score_fn(dict(u), inc, set()) for inc in incidents] for u in units], dtype=np.float32)
            timing["matrix_ms"].append((time.perf_counter() - t0) * 1000)
            t0 = time.perf_counter()
            linear_sum_assignment(-S)
            timing["hungarian_ms"].append((time.perf_counter() - t0) * 1000)

            t0 = time.perf_counter()
            g = GreedyFallbackAllocator(max_distance_km=100).allocate(incidents, [dict(u) for u in units])
            timing["greedy_ms"].append((time.perf_counter() - t0) * 1000)
            rows["greedy"].append(quality(incidents, g))

            t0 = time.perf_counter()
            r = solve_rounds([dict(i) for i in incidents], [dict(u) for u in units], score_fn, max_rounds=3)
            timing["rounds_ms"].append((time.perf_counter() - t0) * 1000)
            rows["rounds"].append(quality(incidents, r))

            if neural is not None:
                neural.reset_episode() if hasattr(neural, "reset_episode") else None
                t0 = time.perf_counter()
                try:
                    rn = solve_rounds([dict(i) for i in incidents], [dict(u) for u in units], score_fn, max_rounds=3,
                                      neural_scorer=neural, gcn_embeddings=None)
                    timing["rounds_nn_ms"].append((time.perf_counter() - t0) * 1000)
                    rows["rounds+nn"].append(quality(incidents, rn))
                except Exception as exc:  # record, do not hide
                    rows["rounds+nn"].append({"error": str(exc)})

        def agg(key, rs):
            vals = [x[key] for x in rs if isinstance(x, dict) and x.get(key) is not None]
            return round(statistics.mean(vals), 3) if vals else None

        summary = {
            "size": f"{n_inc}x{n_units}",
            "timing_median_ms": {k: round(statistics.median(v), 2) for k, v in timing.items() if v},
            "quality": {name: {k: agg(k, rs) for k in ("mean_km", "p90_km", "assigned", "unfilled_slots", "gini_region_mean_km")}
                        for name, rs in rows.items() if rs and "error" not in rs[0]},
        }
        pairs = [(a["mean_km"], b["mean_km"]) for a, b in zip(rows["rounds"], rows["greedy"]) if a["mean_km"] and b["mean_km"]]
        if len(pairs) >= 6 and any(a != b for a, b in pairs):
            stat = wilcoxon([a for a, _ in pairs], [b for _, b in pairs])
            summary["wilcoxon_rounds_vs_greedy_mean_km"] = {"statistic": float(stat.statistic), "p_value": float(stat.pvalue), "n": len(pairs)}
        if rows["rounds+nn"] and "error" in rows["rounds+nn"][0]:
            summary["rounds+nn_error"] = rows["rounds+nn"][0]["error"]
        results.append(summary)
        print(json.dumps(summary))
    return results, neural is not None


def write_markdown(results, neural_ok, seeds):
    lines = [
        "# ResQNet allocation benchmark (measured)",
        "",
        f"Generated by `scripts/benchmark_allocation.py --seeds {seeds}` on {platform.platform()}, Python {platform.python_version()}.",
        f"Synthetic Mumbai scenarios (bbox {BBOX}), {seeds} seeds per size, straight-line distances, role mix 1:1:1.",
        f"Neural pair scorer: {'loaded (weights/manifest.json, domain=mixed)' if neural_ok else 'NOT loaded'}.",
        "",
        "## Timing (median ms)",
        "",
        "| Size (incidents x units) | Score matrix | One Hungarian | Greedy | solve_rounds | solve_rounds + NN |",
        "|---|---|---|---|---|---|",
    ]
    for r in results:
        t = r["timing_median_ms"]
        lines.append(f"| {r['size']} | {t.get('matrix_ms')} | {t.get('hungarian_ms')} | {t.get('greedy_ms')} | {t.get('rounds_ms')} | {t.get('rounds_nn_ms', 'n/a')} |")
    lines += ["", "## Quality (mean over seeds)", "",
              "| Size | Allocator | Mean km | p90 km | Assigned | Unfilled slots | Gini (district mean km) |",
              "|---|---|---|---|---|---|---|"]
    for r in results:
        for name, q in r["quality"].items():
            lines.append(f"| {r['size']} | {name} | {q['mean_km']} | {q['p90_km']} | {q['assigned']} | {q['unfilled_slots']} | {q['gini_region_mean_km']} |")
    lines += ["", "## Paired test (solve_rounds vs greedy, mean km per scenario)", ""]
    for r in results:
        w = r.get("wilcoxon_rounds_vs_greedy_mean_km")
        lines.append(f"- {r['size']}: " + (f"W={w['statistic']:.1f}, p={w['p_value']:.4f}, n={w['n']}" if w else "not enough paired differences"))
    lines += [
        "",
        "## Reading these numbers",
        "",
        "- Distances are straight-line, not road travel time; the live system's OSRM routing is not in this loop.",
        "- `solve_rounds` maximises a blended score (distance, role affinity, severity), so it can accept a longer",
        "  mean distance than greedy in exchange for better role matches and severity priority; compare unfilled slots too.",
        "- The neural scorer was trained on a small synthetic set (n_train=64, see weights/manifest.json). Treat the",
        "  `+NN` rows as a smoke test of the pipeline, not as evidence that the learned scorer helps.",
        "- MARLController is a deterministic penalty heuristic (nothing is learned online); it is not exercised here.",
    ]
    (ROOT / "docs" / "BENCHMARK_RESULTS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (ROOT / "docs" / "benchmark_results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=10)
    ap.add_argument("--sizes", default="10x10,25x40,50x75,100x150")
    args = ap.parse_args()
    sizes = [tuple(int(x) for x in s.split("x")) for s in args.sizes.split(",")]
    results, neural_ok = run(sizes, args.seeds)
    write_markdown(results, neural_ok, args.seeds)
    print("wrote docs/BENCHMARK_RESULTS.md")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONHASHSEED", "0")
    main()
