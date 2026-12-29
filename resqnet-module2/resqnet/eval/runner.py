"""Task execution and the resumable, timeout-safe worker pool behind experiments/run.py.

One task = (size, sweep point, seed, method). The worker builds the scenario (cached per worker), runs the
method, computes the metrics and returns long-format rows. The main process is the only writer of
raw.csv / skipped.csv, so files are never interleaved.

raw.csv columns: experiment, config_hash, scenario_size, sweep, seed, method, metric, value
(spec section 7 plus `sweep`, the sweep-point label, empty when the experiment has no sweep). Undefined
values (e.g. mean distance of an empty assignment) are not written. `runtime_ms` is always the last row of a
task, so a task counts as done on resume only if its runtime_ms row exists.

skipped.csv columns: experiment, config_hash, scenario_size, sweep, seed, method, kind, reason with
kind in {skipped, timeout, error}. On --resume, skipped and errored tasks are retried (a skip is cheap and
may now succeed, e.g. after retraining); timed-out tasks are retried only with --retry-timeouts.

Timeouts: each worker is a separate process fed through its own pipe; a task running longer than
`timeout_s` gets its process killed and replaced, and the task is logged as a timeout.
"""
from __future__ import annotations

import csv
import importlib.metadata as md
import json
import math
import multiprocessing as mp
import multiprocessing.connection as mpc
import os
import platform
import subprocess
import sys
import time
import traceback
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path

from .baselines import MethodSkipped, run_method
from .config import ConfigError, Task, config_hash, expand_tasks, resolve_task
from .exact_mip import slot_objective
from .metrics import compute_metrics
from .pair_score import score_matrix
from .scenarios import make_suite_scenario

RAW_COLUMNS = ["experiment", "config_hash", "scenario_size", "sweep", "seed", "method", "metric", "value"]
SKIP_COLUMNS = ["experiment", "config_hash", "scenario_size", "sweep", "seed", "method", "kind", "reason"]
PACKAGES = ["numpy", "scipy", "pandas", "networkx", "torch", "torch_geometric", "PyYAML", "matplotlib", "highspy"]

_SCN_CACHE: dict = {}


class TooManyErrors(RuntimeError):
    pass


def build_scenario(task: Task, scen_kwargs: dict):
    key = (task.size, task.seed, json.dumps(scen_kwargs, sort_keys=True, default=str))
    if key not in _SCN_CACHE:
        _SCN_CACHE.clear()
        kw = dict(scen_kwargs)
        if "agency_mix" in kw and kw["agency_mix"] is not None:
            kw["agency_mix"] = tuple(kw["agency_mix"])
        _SCN_CACHE[key] = make_suite_scenario(task.seed, task.size[0], task.size[1], **kw)
    return _SCN_CACHE[key]


def execute_task(cfg: dict, task: Task) -> dict:
    """{'rows': [(metric, value), ...]} or {'skip': reason}. Exceptions other than MethodSkipped propagate."""
    scen_kwargs, m, params, ev = resolve_task(cfg, task)
    scn = build_scenario(task, scen_kwargs)
    t0 = time.perf_counter()
    try:
        assignment, meta = run_method(m["method"], scn, params)
    except MethodSkipped as exc:
        return {"skip": str(exc)}
    runtime_ms = (time.perf_counter() - t0) * 1000.0
    vals = compute_metrics(scn, assignment, lam=float(ev["lambda"]))
    S0 = score_matrix(scn.units, scn.incidents, scn.dist_km)  # pre-registered weights, the MIP's objective
    vals["slot_objective"] = slot_objective(scn, assignment, S0)
    vals["slot_objective_syn"] = slot_objective(scn, assignment, S0, synergy=True)
    vals["multi_unit"] = float(bool(meta.get("multi_unit", False)))
    for k, v in meta.items():
        if k != "multi_unit" and isinstance(v, (int, float, bool)):
            vals[k] = float(v)
    rows = [(k, float(v)) for k, v in vals.items() if v is not None and not (isinstance(v, float) and math.isnan(v))]
    rows.append(("runtime_ms", runtime_ms))
    return {"rows": rows}


def _worker_loop(conn, cfg):
    while True:
        try:
            msg = conn.recv()
        except (EOFError, OSError):
            break
        if msg is None:
            break
        tid, task = msg
        try:
            conn.send(("ok", tid, execute_task(cfg, task)))
        except Exception:
            conn.send(("error", tid, traceback.format_exc()))


class _Worker:
    def __init__(self, ctx, cfg):
        self.conn, child = ctx.Pipe()
        self.proc = ctx.Process(target=_worker_loop, args=(child, cfg), daemon=True)
        self.proc.start()
        child.close()
        self.task: Task | None = None
        self.t0 = 0.0

    def stop(self, kill=False):
        try:
            if kill:
                self.proc.kill()
            else:
                self.conn.send(None)
        except Exception:
            pass
        self.proc.join(timeout=5)
        if self.proc.is_alive():
            self.proc.kill()
            self.proc.join(timeout=5)


def _run_pool(cfg, tasks, workers, timeout_s, on_result, on_fail):
    ctx = mp.get_context("spawn")
    pool = [_Worker(ctx, cfg) for _ in range(workers)]
    queue = deque(tasks)
    try:
        while queue or any(w.task is not None for w in pool):
            for w in pool:
                if w.task is None and queue:
                    w.task = queue.popleft()
                    w.t0 = time.monotonic()
                    w.conn.send((0, w.task))
            busy = [w for w in pool if w.task is not None]
            ready = mpc.wait([w.conn for w in busy], timeout=0.5)
            for k, w in enumerate(pool):
                if w.task is None:
                    continue
                if w.conn in ready:
                    try:
                        status, _, payload = w.conn.recv()
                    except (EOFError, OSError):
                        on_fail(w.task, "error", "worker process died")
                        w.stop(kill=True)
                        pool[k] = _Worker(ctx, cfg)
                        continue
                    task, w.task = w.task, None
                    if status == "ok":
                        on_result(task, payload)
                    else:
                        on_fail(task, "error", payload)
                elif time.monotonic() - w.t0 > timeout_s:
                    on_fail(w.task, "timeout", f"exceeded {timeout_s:.0f} s")
                    w.stop(kill=True)
                    pool[k] = _Worker(ctx, cfg)
                elif not w.proc.is_alive():
                    on_fail(w.task, "error", f"worker exited with code {w.proc.exitcode}")
                    pool[k] = _Worker(ctx, cfg)
    finally:
        for w in pool:
            w.stop(kill=w.task is not None)


def _git(*args) -> str:
    try:
        return subprocess.check_output(["git", *args], cwd=Path(__file__).resolve().parent, text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except Exception:
        return ""


def _versions() -> dict:
    out = {}
    for p in PACKAGES:
        try:
            out[p] = md.version(p)
        except md.PackageNotFoundError:
            out[p] = None
    return out


def read_done(raw_path: Path, h: str) -> set:
    done = set()
    if not raw_path.exists() or raw_path.stat().st_size == 0:
        return done
    hashes = set()
    with raw_path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if not row.get("config_hash"):
                continue  # torn last line
            hashes.add(row["config_hash"])
            if row.get("metric") == "runtime_ms":
                done.add((row["scenario_size"], row["sweep"], int(row["seed"]), row["method"]))
    if hashes - {h}:
        raise ConfigError(f"{raw_path} holds rows from config hash(es) {sorted(hashes - {h})}, current config is {h}. "
                          "The config (or the seed split) changed: move the old directory away or use --out-root.")
    return done


def read_timeouts(skip_path: Path, h: str) -> set:
    out = set()
    if not skip_path.exists():
        return out
    with skip_path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row.get("config_hash") == h and row.get("kind") == "timeout":
                out.add((row["scenario_size"], row["sweep"], int(row["seed"]), row["method"]))
    return out


def _append(path: Path, columns: list[str], rows: list[list]):
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(columns)
        w.writerows(rows)


def run_experiment(cfg: dict, out_root: Path, workers: int = 1, resume: bool = False, retry_timeouts: bool = False,
                   max_errors: int = 20, dry_run: bool = False, log=print) -> dict:
    out_dir = Path(out_root) / cfg["experiment"]
    raw_path, skip_path, info_path = out_dir / "raw.csv", out_dir / "skipped.csv", out_dir / "run_info.json"
    h = config_hash(cfg)
    if raw_path.exists() and raw_path.stat().st_size > 0 and not resume:
        raise ConfigError(f"{raw_path} exists; pass --resume to continue it, or move it away to start over")
    done = read_done(raw_path, h)
    timeouts = set() if retry_timeouts else read_timeouts(skip_path, h)
    all_tasks = expand_tasks(cfg)
    todo = [t for t in all_tasks if t.key not in done and t.key not in timeouts]
    log(f"[{cfg['experiment']}] config {h}: {len(all_tasks)} tasks, {len(done)} done, "
        f"{len(timeouts & {t.key for t in all_tasks})} earlier timeouts skipped, {len(todo)} to run, workers={workers}")
    if dry_run:
        return {"todo": len(todo), "total": len(all_tasks)}
    out_dir.mkdir(parents=True, exist_ok=True)

    info = json.loads(info_path.read_text(encoding="utf-8")) if info_path.exists() else {}
    run = {"start_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "argv": sys.argv,
           "workers": workers, "n_tasks_total": len(all_tasks), "n_tasks_todo": len(todo),
           "git_commit": _git("rev-parse", "HEAD"), "git_dirty": bool(_git("status", "--porcelain"))}
    info.update({"experiment": cfg["experiment"], "config_hash": h, "config": cfg,
                 "python": sys.version, "platform": platform.platform(), "cpu_count": os.cpu_count(),
                 "packages": _versions()})
    info.setdefault("runs", []).append(run)
    info_path.write_text(json.dumps(info, indent=2, default=str), encoding="utf-8")

    counts = Counter()
    skip_reasons = Counter()
    t_start = time.monotonic()

    def prefix(task):
        return [cfg["experiment"], h, task.size_label, task.sweep_label, task.seed, task.method_name]

    def progress():
        n = sum(counts.values())
        if n % 50 == 0 or n == len(todo):
            el = time.monotonic() - t_start
            eta = el / n * (len(todo) - n) if n else 0
            log(f"  {n}/{len(todo)} tasks ({dict(counts)}), {el / 60:.1f} min elapsed, ~{eta / 60:.1f} min left")

    def on_result(task, res):
        if "skip" in res:
            counts["skipped"] += 1
            if skip_reasons[(task.method_name, res["skip"])] == 0:
                log(f"  SKIP {task.method_name}: {res['skip']}")
            skip_reasons[(task.method_name, res["skip"])] += 1
            _append(skip_path, SKIP_COLUMNS, [prefix(task) + ["skipped", res["skip"]]])
        else:
            counts["done"] += 1
            _append(raw_path, RAW_COLUMNS, [prefix(task) + [m, repr(v)] for m, v in res["rows"]])
        progress()

    def on_fail(task, kind, msg):
        counts[kind] += 1
        last = msg.strip().splitlines()[-1] if msg.strip() else kind
        log(f"  {kind.upper()} {task.key}: {last}")
        if kind == "error":
            print(msg, file=sys.stderr)
        _append(skip_path, SKIP_COLUMNS, [prefix(task) + [kind, last]])
        progress()
        if counts["error"] > max_errors:
            raise TooManyErrors(f"more than {max_errors} task errors; stopping (see stderr and {skip_path})")

    try:
        if workers <= 0:
            for task in todo:
                try:
                    on_result(task, execute_task(cfg, task))
                except TooManyErrors:
                    raise
                except Exception:
                    on_fail(task, "error", traceback.format_exc())
        else:
            for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
                os.environ.setdefault(var, "1")
            _run_pool(cfg, todo, workers, float(cfg["timeout_s"]), on_result, on_fail)
    finally:
        run.update({"end_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "counts": dict(counts),
                    "skip_reasons": [{"method": m, "reason": r, "n": n} for (m, r), n in skip_reasons.items()]})
        info_path.write_text(json.dumps(info, indent=2, default=str), encoding="utf-8")
    log(f"[{cfg['experiment']}] finished: {dict(counts)} -> {raw_path}")
    return dict(counts)
