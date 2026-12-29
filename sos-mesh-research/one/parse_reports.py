"""Turn ONE ResQNetReport files into long-format results (same layout as the Python simulator).

    python sos-mesh-research/one/parse_reports.py [--root results/paper-mesh/one] [--experiments a,b]

Reads   <root>/<experiment>/runs/<method>/run<NNN>/*_ResQNetReport.txt (+ *_MessageStatsReport.txt)
Writes  <root>/<experiment>/raw.csv     columns: experiment, config_hash, sweep_param, sweep_value, seed,
                                                 method, metric, value
        <root>/<experiment>/latencies.csv  one row per delivered bundle (latency in s, hops)
        <root>/<experiment>/runs.csv    one row per run (meta, counts, sanity flags)
        <root>/<experiment>/sanity.txt  sanity-check summary (also printed)

Metric names (spec docs/SOS_MESH_PROTOCOL_V2.md section 7); suffix _P0/_P1/_P2 = per priority, no suffix =
all priorities:
    created[_Pk], delivered[_Pk], delivery_ratio[_Pk]
    latency_median[_Pk], latency_p90[_Pk]          delivered bundles only, seconds; percentile = linear
                                                   interpolation (numpy default); row omitted if none delivered
    hop_count_mean[_Pk]                            hops of the first delivered copy
    transmissions                                  completed bundle transmissions, any priority (incl. to gateways)
    tx_per_delivered                               transmissions / delivered
    tx_per_delivered_P0                            transmissions (all priorities) / delivered P0
    tx_P0_per_delivered_P0                         P0 transmissions / delivered P0 (the v1 definition)
    energy_per_node_mean                           mean energy units over non-gateway nodes
    energy_per_delivered                           total non-gateway energy / delivered
    network_lifetime_10pct, network_lifetime_50pct time until 10% / 50% of non-gateway nodes are dead;
                                                   right-censored at the run's end time if not reached
    dead_fraction                                  fraction of non-gateway nodes dead at the end
    buffer_occupancy_mean                          time-averaged bundles in store, mean over non-gateway nodes
    drops_evicted[_Pk], drops_expired[_Pk], drops_rejected_full[_Pk]   counts by cause (and priority)
Ratios with a zero denominator are omitted (no NaN rows), so research/stats.py can be used directly.
No sweep: sweep_param = none, sweep_value = default (same as the Python simulator).

Standard library only (pandas is not needed here).
"""
from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import math
import os
import re
import sys
from collections import defaultdict

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEFAULT_ROOT = os.path.join(REPO, "results", "paper-mesh", "one")
PRIOS = ("P0", "P1", "P2")
RAW_COLUMNS = ["experiment", "config_hash", "sweep_param", "sweep_value", "seed", "method", "metric", "value"]
NO_SWEEP_PARAM = "none"     # same convention as the Python simulator
NO_SWEEP_VALUE = "default"
LAT_COLUMNS = ["experiment", "config_hash", "sweep_param", "sweep_value", "seed", "method", "msg_id", "priority",
               "created", "latency", "hops"]


# ----------------------------------------------------------------------------------------- reading
def read_report(path: str) -> dict:
    """Parse one ResQNetReport file into {'meta': {}, 'msg': [..], 'host': [..], 'count': {}}."""
    out = {"meta": {}, "msg": [], "host": [], "count": {}}
    headers = {}
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.reader(f):
            if not row:
                continue
            kind = row[0]
            if kind.startswith("h_"):
                headers[kind[2:]] = row[1:]
            elif kind == "meta":
                out["meta"][row[1]] = row[2] if len(row) > 2 else ""
            elif kind == "count":
                out["count"][row[1]] = float(row[2])
            elif kind in ("msg", "host"):
                out[kind].append(dict(zip(headers.get(kind, []), row[1:])))
    return out


def read_message_stats(path: str) -> dict:
    vals = {}
    if not path or not os.path.exists(path):
        return vals
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^(\w+):\s*(\S+)", line.strip())
            if m:
                try:
                    vals[m.group(1)] = float(m.group(2))
                except ValueError:
                    pass
    return vals


def fnum(s: str):
    return float(s) if s not in (None, "") else None


# ----------------------------------------------------------------------------------------- metrics
def percentile(values, q):
    """numpy.percentile(values, q) with the default 'linear' method."""
    v = sorted(values)
    if not v:
        return None
    pos = (len(v) - 1) * q / 100.0
    lo = math.floor(pos)
    hi = math.ceil(pos)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def mean(values):
    return sum(values) / len(values) if values else None


def compute_metrics(rep: dict) -> dict:
    m = {}
    msgs = rep["msg"]
    end_time = fnum(rep["meta"].get("end_time")) or fnum(rep["meta"].get("sim_time")) or 0.0

    def per(prefix_rows, suffix):
        created = len(prefix_rows)
        deliv = [r for r in prefix_rows if r.get("delivered_time") not in (None, "")]
        m[f"created{suffix}"] = created
        m[f"delivered{suffix}"] = len(deliv)
        if created:
            m[f"delivery_ratio{suffix}"] = len(deliv) / created
        lat = [float(r["delivered_time"]) - float(r["created"]) for r in deliv]
        if lat:
            m[f"latency_median{suffix}"] = percentile(lat, 50)
            m[f"latency_p90{suffix}"] = percentile(lat, 90)
            m[f"hop_count_mean{suffix}"] = mean([float(r["hops"]) for r in deliv if r.get("hops") not in (None, "")])

    per(msgs, "")
    for p in PRIOS:
        per([r for r in msgs if r.get("priority") == p], f"_{p}")

    c = rep["count"]
    tx = c.get("tx_done", 0.0)
    m["transmissions"] = tx
    if m["delivered"]:
        m["tx_per_delivered"] = tx / m["delivered"]
    if m["delivered_P0"]:
        m["tx_per_delivered_P0"] = tx / m["delivered_P0"]
        m["tx_P0_per_delivered_P0"] = c.get("tx_done_P0", 0.0) / m["delivered_P0"]

    nodes = [h for h in rep["host"] if h.get("is_gateway") == "0"]
    energies = [float(h["energy"]) for h in nodes if h.get("energy") not in (None, "")]
    if energies:
        m["energy_per_node_mean"] = mean(energies)
        if m["delivered"]:
            m["energy_per_delivered"] = sum(energies) / m["delivered"]
    if nodes:
        deaths = sorted(float(h["death_time"]) for h in nodes if h.get("death_time") not in (None, ""))
        n = len(nodes)
        for frac, name in ((0.10, "network_lifetime_10pct"), (0.50, "network_lifetime_50pct")):
            k = max(1, math.ceil(frac * n))
            m[name] = deaths[k - 1] if len(deaths) >= k else end_time
        m["dead_fraction"] = len(deaths) / n
        occ = [float(h["occupancy_mean"]) for h in nodes if h.get("occupancy_mean") not in (None, "")]
        if occ:
            m["buffer_occupancy_mean"] = mean(occ)

    for cause in ("evicted", "expired", "rejected_full"):
        tot = 0.0
        for k, p in enumerate(PRIOS):
            v = c.get(f"{cause}_P{k}", 0.0)
            m[f"drops_{cause}_{p}"] = v
            tot += v
        m[f"drops_{cause}"] = tot
    return m


# ----------------------------------------------------------------------------------------- per run
def config_hash(experiment, method, sweep_param, sweep_value, settings_list_path):
    h = hashlib.sha1(f"{experiment}|{method}|{sweep_param}|{sweep_value}".encode())
    if settings_list_path and os.path.exists(settings_list_path):
        with open(settings_list_path, encoding="utf-8") as f:
            files = [ln.strip() for ln in f if ln.strip()]
        for p in files:
            if os.path.basename(p) == "override.txt":
                continue  # per-run names/paths only
            if os.path.exists(p):
                with open(p, "rb") as g:
                    h.update(g.read())
            else:
                h.update(os.path.basename(p).encode())
    return h.hexdigest()[:12]


def parse_run(run_dir: str, experiment: str, method_dir: str):
    reports = glob.glob(os.path.join(run_dir, "*_ResQNetReport.txt"))
    if not reports:
        return None, f"{run_dir}: no ResQNetReport"
    rep = read_report(reports[0])
    meta = rep["meta"]
    if meta.get("complete") != "1":
        return None, f"{run_dir}: incomplete report (run crashed or still running)"
    stats_path = reports[0].replace("_ResQNetReport.txt", "_MessageStatsReport.txt")
    ms = read_message_stats(stats_path)
    method = meta.get("method") or method_dir
    sweep_param = meta.get("sweep_param") or NO_SWEEP_PARAM
    sweep_value = meta.get("sweep_value") or NO_SWEEP_VALUE
    seed = meta.get("seed", "")
    metrics = compute_metrics(rep)
    chash = config_hash(experiment, method, sweep_param, sweep_value, os.path.join(run_dir, "settings_files.txt"))

    c = rep["count"]
    sanity = {
        "delivered_le_created": all(metrics[f"delivered{s}"] <= metrics[f"created{s}"] for s in ("", "_P0", "_P1", "_P2")),
        "msgstats_created_match": (ms.get("created") == metrics["created"]) if "created" in ms else None,
        "msgstats_delivered_match": (ms.get("delivered") == metrics["delivered"]) if "delivered" in ms else None,
        "listener_relayed_eq_tx_done": c.get("listener_relayed") == c.get("tx_done"),
        "method_dir_match": method == method_dir,
        "experiment_match": meta.get("experiment", experiment) == experiment,
    }
    run = {
        "experiment": experiment, "method": method, "run": os.path.basename(run_dir), "seed": seed,
        "sweep_param": sweep_param, "sweep_value": sweep_value, "config_hash": chash,
        "n_hosts": meta.get("n_hosts"), "n_gateways": meta.get("n_gateways"), "sim_time": meta.get("sim_time"),
        **{f"sanity_{k}": v for k, v in sanity.items()},
        **{k: metrics.get(k) for k in ("created", "delivered", "delivery_ratio", "transmissions")},
    }
    rows = [{"experiment": experiment, "config_hash": chash, "sweep_param": sweep_param, "sweep_value": sweep_value,
             "seed": seed, "method": method, "metric": k, "value": v}
            for k, v in metrics.items() if v is not None and not (isinstance(v, float) and math.isnan(v))]
    lats = [{"experiment": experiment, "config_hash": chash, "sweep_param": sweep_param, "sweep_value": sweep_value,
             "seed": seed, "method": method, "msg_id": r["msg_id"], "priority": r["priority"], "created": r["created"],
             "latency": float(r["delivered_time"]) - float(r["created"]), "hops": r.get("hops", "")}
            for r in rep["msg"] if r.get("delivered_time") not in (None, "")]
    return (run, rows, lats), None


def sweep_sort_key(v):
    try:
        return (0, float(v))
    except (TypeError, ValueError):
        return (1, str(v))


def parse_experiment(root: str, experiment: str) -> bool:
    base = os.path.join(root, experiment, "runs")
    if not os.path.isdir(base):
        print(f"[{experiment}] no runs under {base}")
        return False
    runs, rows, lats, problems = [], [], [], []
    for method_dir in sorted(os.listdir(base)):
        mpath = os.path.join(base, method_dir)
        if not os.path.isdir(mpath):
            continue
        for run_name in sorted(os.listdir(mpath)):
            rdir = os.path.join(mpath, run_name)
            if not os.path.isdir(rdir):
                continue
            res, err = parse_run(rdir, experiment, method_dir)
            if err:
                problems.append(err)
                continue
            runs.append(res[0])
            rows.extend(res[1])
            lats.extend(res[2])

    out_dir = os.path.join(root, experiment)
    with open(os.path.join(out_dir, "raw.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=RAW_COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    with open(os.path.join(out_dir, "latencies.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LAT_COLUMNS)
        w.writeheader()
        for r in lats:
            w.writerow(r)
    if runs:
        cols = list(runs[0].keys())
        with open(os.path.join(out_dir, "runs.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in runs:
                w.writerow(r)

    lines = [f"experiment {experiment}: {len(runs)} complete runs, {len(rows)} metric rows, {len(problems)} problems"]
    for k in [c for c in (runs[0].keys() if runs else []) if c.startswith("sanity_")]:
        bad = [f"{r['method']}/{r['run']}" for r in runs if r[k] is False]
        lines.append(f"  {k}: {'OK' if not bad else 'FAILED in ' + ', '.join(bad[:10]) + (' ...' if len(bad) > 10 else '')}")
    # same message schedule for every method with the same (sweep value, seed)
    created = defaultdict(set)
    for r in runs:
        created[(r["sweep_value"], r["seed"])].add(r["created"])
    diff = [k for k, v in created.items() if len(v) > 1]
    lines.append("  same_created_count_across_methods: " + ("OK" if not diff else f"DIFFERS for {diff[:5]}"))
    # epidemic upper bound (expected with large buffers; not guaranteed under contention)
    by = defaultdict(dict)
    for r in runs:
        by[(r["sweep_value"], r["seed"])][r["method"]] = r["delivery_ratio"]
    viol = total = 0
    for d in by.values():
        if "epidemic" not in d or d["epidemic"] is None:
            continue
        for meth, v in d.items():
            if meth != "epidemic" and v is not None:
                total += 1
                viol += v > d["epidemic"] + 1e-12
    if total:
        lines.append(f"  epidemic_delivery_upper_bound: {viol}/{total} paired runs where another method beat epidemic "
                     "(expected small; investigate if large)")
    for p in problems[:20]:
        lines.append("  problem: " + p)
    text = "\n".join(lines) + "\n"
    with open(os.path.join(out_dir, "sanity.txt"), "w", encoding="utf-8") as f:
        f.write(text)
    sys.stdout.write(text)
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--experiments", default="", help="comma list (default: every folder under --root)")
    a = ap.parse_args()
    exps = [e for e in a.experiments.split(",") if e] or sorted(
        d for d in os.listdir(a.root) if os.path.isdir(os.path.join(a.root, d, "runs")))
    if not exps:
        print(f"no experiments under {a.root}")
        return 1
    for e in exps:
        parse_experiment(a.root, e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
