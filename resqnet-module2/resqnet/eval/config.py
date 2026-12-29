"""Experiment configuration: YAML loading, seed guard, sweep expansion, task list, config hash.

YAML schema (experiments/configs/*.yaml):

    experiment: main                     # output dir name under results/paper-allocation/
    description: ...                     # free text
    claim: ...                           # which paper claim it supports (free text)
    seeds: 1000-1999                     # "a-b", "a,b,c", an int or a list; every seed must be in 1000-1999
    seed_assignment: split               # split: seeds divided evenly across sizes; all: every size x every seed
    sizes: [[20, 10], [50, 30]]          # [U, I] pairs
    scenario: {grid_size: 3, closure_fraction: 0.0, closure_info: informed, surge: false}
    eval: {lambda: 0.0513}               # metric options
    methods:                             # a key from baselines.METHODS, or a dict:
      - resqnet
      - {name: resqnet_r1, method: resqnet, params: {max_rounds: 1}}
      - {name: resqnet_lambda0, method: resqnet, eval: {lambda: 0.0}}
    sweep:                               # optional
      grid: {scenario.closure_fraction: [0.0, 0.1], scenario.closure_info: [informed, stale]}
      # or  grid: {lambda: [0.0202, 0.0513]}   (lambda sets eval.lambda and the methods' lam)
      # or  weight_simplex: {step: 0.1}        (sets method weights (W_DIST, W_ROLE, W_SEV))
    timeout_s: 600                       # per (scenario, method) task
    recommended_workers: 1               # optional hint, printed by run.py (e.g. scaling)

Seeds: tuning 0-199 (never reported), v1 test 200-249 (frozen), v2 test 1000-1999. The loader rejects any
seed outside TEST_SEEDS.
"""
from __future__ import annotations

import copy
import hashlib
import itertools
import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .baselines import KNOWN_PARAMS, METHODS
from .pair_score import weight_simplex

TEST_SEEDS = (1000, 1999)
SCENARIO_KEYS = {"grid_size", "closure_fraction", "closure_info", "surge", "surge_share", "side_km", "agency_mix"}
EVAL_KEYS = {"lambda"}
TOP_KEYS = {"experiment", "description", "claim", "seeds", "seed_assignment", "sizes", "scenario", "eval",
            "methods", "sweep", "timeout_s", "recommended_workers", "notes"}


class ConfigError(ValueError):
    pass


def parse_seeds(spec) -> list[int]:
    if isinstance(spec, int):
        return [spec]
    if isinstance(spec, (list, tuple)):
        out: list[int] = []
        for s in spec:
            out += parse_seeds(s)
        return out
    out = []
    for part in str(spec).replace(" ", "").split(","):
        if not part:
            continue
        rng = re.fullmatch(r"(-?\d+)-(-?\d+)", part)
        if rng:
            a, b = int(rng.group(1)), int(rng.group(2))
            if b < a:
                raise ConfigError(f"bad seed range '{part}'")
            out += list(range(a, b + 1))
        elif re.fullmatch(r"-?\d+", part):
            out.append(int(part))
        else:
            raise ConfigError(f"bad seed spec '{part}'")
    return out


def check_seeds(seeds: list[int]) -> list[int]:
    if not seeds:
        raise ConfigError("no seeds")
    bad = [s for s in seeds if not TEST_SEEDS[0] <= s <= TEST_SEEDS[1]]
    if bad:
        raise ConfigError(f"seeds outside the v2 test range {TEST_SEEDS[0]}-{TEST_SEEDS[1]}: {bad[:10]}"
                          f"{'...' if len(bad) > 10 else ''} (tuning 0-199 and v1 test 200-249 must not be used here)")
    if len(set(seeds)) != len(seeds):
        raise ConfigError("duplicate seeds")
    return sorted(seeds)


def _norm_method(m) -> dict:
    if isinstance(m, str):
        m = {"name": m}
    if not isinstance(m, dict) or "name" not in m:
        raise ConfigError(f"bad method entry {m!r}")
    out = {"name": str(m["name"]), "method": str(m.get("method", m["name"])), "params": dict(m.get("params") or {}),
           "eval": dict(m.get("eval") or {})}
    if out["method"] not in METHODS:
        raise ConfigError(f"unknown method '{out['method']}'; known: {sorted(METHODS)}")
    bad = set(out["params"]) - KNOWN_PARAMS
    if bad:
        raise ConfigError(f"method {out['name']}: unknown params {sorted(bad)}")
    bad = set(out["eval"]) - EVAL_KEYS
    if bad:
        raise ConfigError(f"method {out['name']}: unknown eval keys {sorted(bad)}")
    return out


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:g}"
    if isinstance(v, (list, tuple)):
        return ",".join(_fmt(x) for x in v)
    return str(v).lower() if isinstance(v, bool) else str(v)


def expand_sweep(sweep: dict | None) -> list[tuple[str, dict]]:
    """[(label, overrides)], overrides keyed 'scenario.x', 'eval.x', 'method.x' or 'lambda'. No sweep -> [('', {})]."""
    if not sweep:
        return [("", {})]
    if "weight_simplex" in sweep:
        step = float((sweep["weight_simplex"] or {}).get("step", 0.1))
        return [(f"w={_fmt(w)}", {"method.weights": list(w)}) for w in weight_simplex(step)]
    if "grid" in sweep:
        grid = sweep["grid"]
        keys = list(grid)
        for k in keys:
            head = k.split(".", 1)[0]
            if k != "lambda" and head not in ("scenario", "eval", "method"):
                raise ConfigError(f"sweep key '{k}' must be 'lambda' or start with scenario./eval./method.")
            if head == "scenario" and k.split(".", 1)[1] not in SCENARIO_KEYS:
                raise ConfigError(f"unknown scenario key in sweep '{k}'")
        out = []
        for combo in itertools.product(*(grid[k] for k in keys)):
            ov = dict(zip(keys, combo))
            label = "|".join(f"{k.split('.')[-1]}={_fmt(v)}" for k, v in ov.items())
            out.append((label, ov))
        return out
    raise ConfigError("sweep must contain 'grid' or 'weight_simplex'")


def load_config(path: str | Path, seeds_override: str | None = None) -> dict:
    import yaml

    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return normalize_config(raw, seeds_override=seeds_override, source=str(path))


def normalize_config(raw: dict, seeds_override: str | None = None, source: str = "<dict>") -> dict:
    if not isinstance(raw, dict):
        raise ConfigError(f"{source}: top level must be a mapping")
    unknown = set(raw) - TOP_KEYS
    if unknown:
        raise ConfigError(f"{source}: unknown keys {sorted(unknown)}")
    cfg = copy.deepcopy(raw)
    if "experiment" not in cfg:
        raise ConfigError(f"{source}: 'experiment' missing")
    # The config's own seeds are checked even when --seeds overrides them.
    cfg["seeds"] = check_seeds(parse_seeds(cfg.get("seeds", "")))
    if seeds_override:
        cfg["seeds"] = check_seeds(parse_seeds(seeds_override))
    cfg.setdefault("seed_assignment", "split")
    if cfg["seed_assignment"] not in ("split", "all"):
        raise ConfigError("seed_assignment must be 'split' or 'all'")
    sizes = cfg.get("sizes") or []
    if not sizes:
        raise ConfigError("sizes missing")
    cfg["sizes"] = [[int(u), int(i)] for u, i in sizes]
    cfg["scenario"] = dict(cfg.get("scenario") or {})
    bad = set(cfg["scenario"]) - SCENARIO_KEYS
    if bad:
        raise ConfigError(f"unknown scenario keys {sorted(bad)}")
    cfg["eval"] = {"lambda": 0.0513, **dict(cfg.get("eval") or {})}
    if set(cfg["eval"]) - EVAL_KEYS:
        raise ConfigError(f"unknown eval keys {sorted(set(cfg['eval']) - EVAL_KEYS)}")
    cfg["methods"] = [_norm_method(m) for m in cfg.get("methods") or []]
    if not cfg["methods"]:
        raise ConfigError("no methods")
    names = [m["name"] for m in cfg["methods"]]
    if len(set(names)) != len(names):
        raise ConfigError("duplicate method names")
    cfg["timeout_s"] = float(cfg.get("timeout_s", 600))
    expand_sweep(cfg.get("sweep"))  # validate
    return cfg


def config_hash(cfg: dict) -> str:
    """Hash of everything that changes results (seeds excluded so a resumed or extended run keeps its hash)."""
    keep = {k: cfg.get(k) for k in ("experiment", "sizes", "scenario", "eval", "methods", "sweep", "seed_assignment")}
    if cfg.get("seed_assignment") == "split":
        keep["seeds"] = cfg.get("seeds")  # with split, the seed set decides which size each seed gets
    return hashlib.sha256(json.dumps(keep, sort_keys=True, default=str).encode()).hexdigest()[:12]


@dataclass(frozen=True)
class Task:
    size: tuple[int, int]
    sweep_label: str
    seed: int
    method_name: str

    @property
    def size_label(self) -> str:
        return f"{self.size[0]}x{self.size[1]}"

    @property
    def key(self) -> tuple[str, str, int, str]:
        return (self.size_label, self.sweep_label, self.seed, self.method_name)


def seeds_by_size(cfg: dict) -> dict[tuple[int, int], list[int]]:
    sizes = [tuple(s) for s in cfg["sizes"]]
    if cfg["seed_assignment"] == "all" or len(sizes) == 1:
        return {s: list(cfg["seeds"]) for s in sizes}
    chunks = np.array_split(np.asarray(cfg["seeds"]), len(sizes))
    return {s: [int(x) for x in c] for s, c in zip(sizes, chunks)}


def expand_tasks(cfg: dict) -> list[Task]:
    tasks = []
    for size, seeds in seeds_by_size(cfg).items():
        for label, _ in expand_sweep(cfg.get("sweep")):
            for seed in seeds:
                for m in cfg["methods"]:
                    tasks.append(Task(size, label, seed, m["name"]))
    return tasks


def resolve_task(cfg: dict, task: Task) -> tuple[dict, dict, dict, dict]:
    """(scenario_kwargs, method_entry, method_params, eval_opts) for a task, sweep overrides applied."""
    overrides = dict(expand_sweep(cfg.get("sweep")))[task.sweep_label]
    scen = dict(cfg["scenario"])
    ev = dict(cfg["eval"])
    m = next(x for x in cfg["methods"] if x["name"] == task.method_name)
    params = dict(m["params"])
    for k, v in overrides.items():
        if k == "lambda":
            ev["lambda"] = float(v)
            params["lam"] = float(v)
        else:
            head, key = k.split(".", 1)
            {"scenario": scen, "eval": ev, "method": params}[head][key] = v
    # Methods that optimise J (greedy_delta_j) use the experiment's lambda; a per-method evaluator ablation
    # (e.g. resqnet_lambda0: eval lambda = 0) changes only how the assignment is scored.
    params.setdefault("lam", float(ev["lambda"]))
    ev.update(m["eval"])
    return scen, m, params, ev
