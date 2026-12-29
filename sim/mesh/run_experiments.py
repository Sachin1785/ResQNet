"""Run the mesh experiments for the paper. Standard library only; run from the repository root.

    python -m sim.mesh.run_experiments --list
    python -m sim.mesh.run_experiments --experiment smoke
    python -m sim.mesh.run_experiments --experiment main --experiment ablation --workers 8
    python -m sim.mesh.run_experiments --all
    python -m sim.mesh.run_experiments --config path/to/custom.json
    python -m sim.mesh.run_experiments --experiment main --field-params results/paper-mesh/field/field_params.json
    python -m sim.mesh.run_experiments --legacy            # v1 summary with the frozen v1 simulator

Each experiment is a JSON file in sim/mesh/configs/ (schema in sim/mesh/experiments.py). Output, per
experiment, under --out (default results/paper-mesh/python):

    <experiment>/raw.csv        experiment, config_hash, sweep_param, sweep_value, seed, method, metric, value
    <experiment>/latencies.csv  per-bundle latencies (only if the experiment sets record_latencies)
    <experiment>/run_info.json  experiment definition, versions, git commit, timing
    <experiment>/runs/*.json    one shard per run; existing shards are skipped (resumable), --force reruns

With --field-params, the output goes to <experiment>-field/ so it never mixes with default runs.
"""
import argparse
import csv
import datetime as _dt
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

from sim.mesh import experiments as E
from sim.mesh.simulator import REPO_ROOT, Config, Simulation

DEFAULT_OUT = os.path.join(REPO_ROOT, "results", "paper-mesh", "python")
RAW_COLUMNS = ["experiment", "config_hash", "sweep_param", "sweep_value", "seed", "method", "metric", "value"]
LAT_COLUMNS = ["experiment", "config_hash", "sweep_param", "sweep_value", "seed", "method", "msg_id", "priority",
               "created_s", "delivered_s", "latency_s", "hops"]


def _shard_path(out_dir, job):
    safe = "".join(ch if ch.isalnum() or ch in "-_+." else "_" for ch in job["method"])
    return os.path.join(out_dir, "runs", f"{safe}__{job['config_hash']}__s{job['seed']}.json")


def run_job(job, out_dir):
    """Run one simulation and write its shard atomically. Top-level so worker processes can pickle it."""
    cfg = Config.from_dict(job["config"])
    sim = Simulation(cfg)
    metrics = sim.run()
    shard = {k: job[k] for k in ("experiment", "method", "sweep_param", "sweep_value", "seed", "config_hash")}
    shard["metrics"] = metrics
    shard["latencies"] = sim.latency_records() if cfg.record_latencies else None
    path = _shard_path(out_dir, job)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(shard, f)
    os.replace(tmp, path)
    return metrics.get("wall_time_s", 0.0)


def _git_commit():
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
    except Exception:  # noqa: BLE001  git missing is fine
        return None


def _fmt(v):
    if isinstance(v, float):
        return repr(v)
    return "" if v is None else str(v)


def merge(exp_name, jobs, out_dir):
    """Combine shards of the current job list into raw.csv (and latencies.csv). Returns missing count."""
    missing = 0
    n_lat = 0
    raw_path = os.path.join(out_dir, "raw.csv")
    lat_path = os.path.join(out_dir, "latencies.csv")
    with open(raw_path + ".tmp", "w", newline="", encoding="utf-8") as fr, \
            open(lat_path + ".tmp", "w", newline="", encoding="utf-8") as fl:
        wr, wl = csv.writer(fr), csv.writer(fl)
        wr.writerow(RAW_COLUMNS)
        wl.writerow(LAT_COLUMNS)
        for job in jobs:
            p = _shard_path(out_dir, job)
            if not os.path.exists(p):
                missing += 1
                continue
            with open(p, encoding="utf-8") as f:
                shard = json.load(f)
            key = [exp_name, job["config_hash"], job["sweep_param"], job["sweep_value"], job["seed"], job["method"]]
            for metric in sorted(shard["metrics"]):
                v = shard["metrics"][metric]
                if v is None:
                    continue
                wr.writerow(key + [metric, _fmt(v)])
            for r in shard.get("latencies") or []:
                n_lat += 1
                wl.writerow(key + [r["msg_id"], r["priority"], _fmt(r["created_s"]), _fmt(r["delivered_s"]),
                                   _fmt(r["latency_s"]), _fmt(r["hops"])])
    os.replace(raw_path + ".tmp", raw_path)
    if n_lat:
        os.replace(lat_path + ".tmp", lat_path)
    else:
        os.remove(lat_path + ".tmp")
    return missing


def run_experiment(exp, out_root, workers, seeds=None, field_params=None, force=False, field_params_path=None):
    name = exp["name"] + ("-field" if field_params else "")
    out_dir = os.path.join(out_root, name)
    os.makedirs(os.path.join(out_dir, "runs"), exist_ok=True)
    jobs = E.expand(exp, seeds=seeds, field_params=field_params)
    for j in jobs:
        j["experiment"] = name
    for mf in sorted({j["config"]["map_file"] for j in jobs if j["config"]["mobility"] == "map"}):
        p = mf if os.path.isabs(mf) else os.path.join(REPO_ROOT, mf)
        if not os.path.exists(p):
            print(f"[{name}] SKIPPED: map file {p} is missing. Build it first:\n"
                  f"    uv run --with osmnx python sim/maps/build_osm_wkt.py", flush=True)
            return len(jobs)
    todo =[j for j in jobs if force or not os.path.exists(_shard_path(out_dir, j))]
    started = _dt.datetime.now().isoformat(timespec="seconds")
    print(f"[{name}] {len(jobs)} runs, {len(jobs) - len(todo)} already done, {len(todo)} to run, workers={workers}",
          flush=True)
    t0 = time.time()
    cpu = 0.0
    done = 0
    failures = []

    def progress():
        el = time.time() - t0
        eta = el / done * (len(todo) - done) if done else 0
        print(f"[{name}] {done}/{len(todo)} elapsed {el:.0f}s eta {eta:.0f}s", flush=True)

    if workers <= 1:
        for j in todo:
            cpu += run_job(j, out_dir)
            done += 1
            if done % 10 == 0 or done == len(todo):
                progress()
    elif todo:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(run_job, j, out_dir): j for j in todo}
            for fut in as_completed(futs):
                try:
                    cpu += fut.result()
                except Exception as e:  # noqa: BLE001  keep going; the run is retried next time
                    j = futs[fut]
                    failures.append(f"{j['method']} {j['sweep_value']} seed {j['seed']}: {e!r}")
                    print(f"[{name}] FAILED {failures[-1]}", flush=True)
                done += 1
                if done % max(1, len(todo) // 20) == 0 or done == len(todo):
                    progress()
    missing = merge(name, jobs, out_dir)
    info = {
        "experiment": name,
        "definition": {k: v for k, v in exp.items() if not k.startswith("_")},
        "config_file": os.path.relpath(exp["_path"], REPO_ROOT) if "_path" in exp else None,
        "field_params": field_params,
        "field_params_file": field_params_path,
        "n_runs": len(jobs),
        "n_missing": missing,
        "failures": failures,
        "seeds": sorted({j["seed"] for j in jobs}),
        "methods": sorted({j["method"] for j in jobs}),
        "sweep_param": jobs[0]["sweep_param"] if jobs else None,
        "sweep_values": sorted({j["sweep_value"] for j in jobs}),
        "config_hashes": sorted({(j["method"], j["sweep_value"], j["config_hash"]) for j in jobs}),
        "example_config": jobs[0]["config"] if jobs else None,
        "git_commit": _git_commit(),
        "python": sys.version,
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "workers": workers,
        "started": started,
        "finished": _dt.datetime.now().isoformat(timespec="seconds"),
        "elapsed_s_this_invocation": round(time.time() - t0, 1),
        "cpu_s_this_invocation": round(cpu, 1),
    }
    with open(os.path.join(out_dir, "run_info.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2, default=str)
    print(f"[{name}] wrote {os.path.join(out_dir, 'raw.csv')} ({missing} runs missing)", flush=True)
    return missing


# ----------------------------------------------------------------------------- legacy v1 summary

def legacy_summarize(runs):
    """Unchanged from the v1 run_experiments.py so the JSON comes out identical."""
    def m(path):
        vals = []
        for r in runs:
            v = r
            for p in path:
                v = v.get(p) if isinstance(v, dict) else None
            if v is not None:
                vals.append(v)
        if not vals:
            return None
        return round(statistics.mean(vals), 3), round(statistics.pstdev(vals), 3)

    return {
        "P0_delivery": m(["P0", "delivery_ratio"]),
        "P1_delivery": m(["P1", "delivery_ratio"]),
        "P2_delivery": m(["P2", "delivery_ratio"]),
        "P0_median_latency_s": m(["P0", "median_latency_s"]),
        "tx_per_delivered_P0": m(["tx_per_delivered_p0"]),
        "transmissions": m(["transmissions"]),
        "mean_energy_per_node": m(["mean_energy_per_node"]),
    }


def legacy_main(seeds, duration, nodes, out_dir):
    """Regenerate sim/mesh/results/{results.json,RESULTS.md} with the frozen v1 simulator."""
    from sim.mesh.legacy_v1 import Config as V1Config
    from sim.mesh.legacy_v1 import Simulation as V1Simulation

    protocols = ("epidemic", "spray_wait", "gossip")
    results = {}
    t0 = time.time()
    for proto in protocols:
        runs = [V1Simulation(proto, V1Config(seed=s, duration=duration, n_nodes=nodes)).run() for s in range(1, seeds + 1)]
        results[proto] = {"runs": runs, "summary": legacy_summarize(runs)}
        print(proto, json.dumps(results[proto]["summary"]))
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "results.json"), "w") as f:
        json.dump(results, f, indent=2)
    c = V1Config()
    lines = [
        "# SOS Mesh simulation results",
        "",
        f"`sim/mesh/run_experiments.py --seeds {seeds} --duration {duration} --nodes {nodes}`; "
        f"{c.width:.0f}x{c.height:.0f} m, BLE range {c.ble_range:.0f} m, {c.n_gateways} gateways, "
        f"{c.n_messages} messages (P0/P1/P2 mix {c.priority_mix}), random-waypoint walking. Mean ± std over seeds. "
        f"Wall time {time.time() - t0:.0f}s.",
        "",
        "| Protocol | P0 delivery | P1 delivery | P2 delivery | P0 median latency (s) | Tx per delivered P0 | Total tx | Energy / node |",
        "|---|---|---|---|---|---|---|---|",
    ]
    fmt = lambda v: "n/a" if v is None else f"{v[0]} ± {v[1]}"  # noqa: E731
    for proto in protocols:
        s = results[proto]["summary"]
        lines.append(f"| {proto} | {fmt(s['P0_delivery'])} | {fmt(s['P1_delivery'])} | {fmt(s['P2_delivery'])} | "
                     f"{fmt(s['P0_median_latency_s'])} | {fmt(s['tx_per_delivered_P0'])} | {fmt(s['transmissions'])} | "
                     f"{fmt(s['mean_energy_per_node'])} |")
    lines += ["", "Model limits: unit-disc radio, no interference/collisions, no BLE advertising payload limits,",
              "synthetic mobility. Use these to tune parameters before field tests, not as field-performance claims."]
    with open(os.path.join(out_dir, "RESULTS.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))


# ----------------------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--experiment", "-e", action="append", default=[], help="experiment name (repeatable)")
    ap.add_argument("--all", action="store_true", help="every experiment in sim/mesh/configs except smoke")
    ap.add_argument("--config", action="append", default=[], help="path to an experiment JSON (repeatable)")
    ap.add_argument("--list", action="store_true", help="list experiments and their run counts")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    ap.add_argument("--seeds", type=int, default=None, help="override the number of seeds")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--field-params", default=None, help="field_params.json from analyze_field_logs.py")
    ap.add_argument("--force", action="store_true", help="rerun runs whose shard already exists")
    ap.add_argument("--legacy", action="store_true", help="v1 summary with the frozen v1 simulator")
    ap.add_argument("--duration", type=int, default=3600, help="--legacy only")
    ap.add_argument("--nodes", type=int, default=120, help="--legacy only")
    ap.add_argument("--legacy-out", default=os.path.join(DEFAULT_OUT, "legacy_v1"),
                    help="--legacy only; use sim/mesh/results to overwrite the committed files")
    a = ap.parse_args(argv)

    if a.legacy:
        legacy_main(a.seeds or 5, a.duration, a.nodes, a.legacy_out)
        return 0
    if a.list:
        for name in E.list_experiments():
            exp = E.load_experiment(name)
            print(f"{name:26s} {len(E.expand(exp)):6d} runs  {exp.get('description', '')}")
        return 0
    exps = [E.load_experiment(n) for n in a.experiment] + [E.load_experiment(p) for p in a.config]
    if a.all:
        exps += [E.load_experiment(n) for n in E.list_experiments() if n not in ("smoke",)]
    if not exps:
        ap.error("give --experiment NAME, --config FILE, --all, --list or --legacy")
    fp = E.load_field_params(a.field_params) if a.field_params else None
    missing = 0
    for exp in exps:
        missing += run_experiment(exp, a.out, a.workers, seeds=a.seeds, field_params=fp, force=a.force,
                                  field_params_path=a.field_params)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
