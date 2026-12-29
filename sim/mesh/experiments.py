"""Experiment definitions: JSON files in sim/mesh/configs/ expanded into jobs. Standard library only.

Experiment file schema (all keys except `name` optional):

    {
      "name": "main",
      "description": "free text",
      "seeds": 30,                 # seeds seed_start .. seed_start + seeds - 1
      "seed_start": 1,
      "base": {<Config field>: value, ...},
      "methods": "all" | [ "epidemic", ..., {"name": "resqnet-no_acks", "protocol": "resqnet",
                                             "config": {"switches": {"acks": false}}} ],
      "sweep": {"param": "<Config field>", "values": [...]},     # optional, one parameter
      "record_latencies": true     # also write per-bundle latencies.csv
    }

Precedence when building a run's Config (later wins):
    Config defaults < field params (--field-params) < "base" < method "config" < sweep value.
So field-measured parameters replace defaults but never a value an experiment sets on purpose
(e.g. crosscheck pins ble_range to match ONE), and a sweep always sets its own parameter.
"""
import copy
import hashlib
import json
import os

from sim.mesh.protocols import PROTOCOLS
from sim.mesh.simulator import Config

CONFIG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "configs")
ALL_METHODS = ["epidemic", "flood_hop", "spray_wait", "prophet", "maxprop", "direct", "gossip_v1", "resqnet"]
NO_SWEEP = ("none", "default")
FIELD_PARAM_KEYS = ("ble_range", "link_capacity")


def list_experiments():
    return sorted(f[:-5] for f in os.listdir(CONFIG_DIR) if f.endswith(".json"))


def load_experiment(name_or_path):
    path = name_or_path if name_or_path.endswith(".json") else os.path.join(CONFIG_DIR, name_or_path + ".json")
    with open(path, encoding="utf-8") as f:
        exp = json.load(f)
    exp.setdefault("name", os.path.splitext(os.path.basename(path))[0])
    exp["_path"] = path
    return exp


def load_field_params(path):
    """Read the `params` of a field_params.json written by analyze_field_logs.py."""
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    params = d.get("params", d)
    bad = [k for k in params if k not in FIELD_PARAM_KEYS]
    if bad:
        raise ValueError(f"field params {bad} not supported; allowed: {FIELD_PARAM_KEYS}")
    return {k: v for k, v in params.items() if v is not None}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = copy.deepcopy(v)
    return out


def methods_of(exp):
    ms = exp.get("methods", "all")
    if ms == "all":
        ms = ALL_METHODS
    out = []
    for m in ms:
        if isinstance(m, str):
            m = {"name": m, "protocol": m}
        m.setdefault("protocol", m["name"])
        m.setdefault("config", {})
        if m["protocol"] not in PROTOCOLS:
            raise ValueError(f"{exp['name']}: unknown protocol {m['protocol']!r}")
        out.append(m)
    return out


def config_hash(cfg_dict):
    d = {k: v for k, v in cfg_dict.items() if k != "seed" and k not in Config.OUTPUT_ONLY}
    return hashlib.sha1(json.dumps(d, sort_keys=True).encode()).hexdigest()[:12]


def sweep_label(v):
    if isinstance(v, float) and v.is_integer():
        return str(int(v)) if abs(v) >= 1 else repr(v)
    return str(v)


def expand(exp, seeds=None, field_params=None):
    """Return the list of jobs (dicts) for one experiment."""
    n_seeds = seeds if seeds is not None else int(exp.get("seeds", 30))
    start = int(exp.get("seed_start", 1))
    base = _merge(field_params or {}, exp.get("base", {}))
    sweep = exp.get("sweep")
    points = [(sweep["param"], v) for v in sweep["values"]] if sweep else [(None, None)]
    jobs = []
    for param, value in points:
        for m in methods_of(exp):
            d = _merge(base, m["config"])
            d["protocol"] = m["protocol"]
            if param is not None:
                d[param] = value
            d["record_latencies"] = bool(exp.get("record_latencies", False))
            cfg = Config.from_dict(d)            # validates keys early
            cd = cfg.to_dict()
            h = config_hash(cd)
            for s in range(start, start + n_seeds):
                cd_s = dict(cd, seed=s)
                jobs.append({
                    "experiment": exp["name"],
                    "method": m["name"],
                    "sweep_param": param if param is not None else NO_SWEEP[0],
                    "sweep_value": sweep_label(value) if param is not None else NO_SWEEP[1],
                    "seed": s,
                    "config_hash": h,
                    "config": cd_s,
                })
    return jobs
