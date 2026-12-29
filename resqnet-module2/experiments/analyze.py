"""Summaries, paired tests, LaTeX tables and sanity checks for the v2 allocation experiments.

    python experiments/analyze.py --experiment main          # one experiment
    python experiments/analyze.py --all                      # every experiment directory with a raw.csv

Reads results/paper-allocation/<experiment>/raw.csv and writes, in the same directory:
    summary.csv    mean, std, median, n, 95 % bootstrap CI per (scenario_size, sweep, method, metric)
    tests.csv      paired Wilcoxon (by seed) of the reference method (resqnet) against every other method
                   (in the ablation experiment: every ablation), per (scenario_size, sweep) and metric,
                   Holm-corrected across the WHOLE table, rank-biserial r, win/tie/loss
    tables/*.tex   booktabs tables (research.stats.to_latex_table / tests_to_latex), one pair per group
                   (skipped when an experiment has more than MAX_TABLE_GROUPS groups, e.g. the weight sweep)
    sanity.json    automatic checks (see SANITY in experiments/README.md)
Derived metrics: opt_gap_pct / opt_gap_syn_pct = 100 (OPT - value) / OPT per seed, against exact_mip /
exact_mip_syn when HiGHS reported optimality (mip_status 0).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE_ROOT = HERE.parent
REPO_ROOT = MODULE_ROOT.parent
for p in (str(MODULE_ROOT), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from research import stats  # noqa: E402

DEFAULT_ROOT = REPO_ROOT / "results" / "paper-allocation"
BY = ["scenario_size", "sweep"]
REFERENCE = "resqnet"
MAX_TABLE_GROUPS = 12

TEST_METRICS = ["J", "E", "S", "G", "min_f", "slot_fill", "unserved_critical", "dist_mean", "time_mean",
                "over_8min_share", "runtime_ms", "slot_objective", "slot_objective_syn", "opt_gap_pct", "opt_gap_syn_pct"]
TABLE_METRICS = ["J", "E", "S", "G", "min_f", "slot_fill", "unserved_critical", "dist_mean", "time_mean", "runtime_ms"]
GAP_TABLE_METRICS = ["opt_gap_pct", "opt_gap_syn_pct", "slot_objective", "J"]
TEST_TABLE_METRICS = ["J", "slot_fill", "unserved_critical", "dist_mean"]
# Confirmatory family: the metrics the paper makes claims on. Holm correction is applied within this family
# only (per experiment); every other metric is tested too but reported as exploratory, with its own Holm
# correction, so the confirmatory p-values are not diluted by redundant or descriptive metrics (runtime,
# slot_objective next to opt_gap, ...). Fixed before any v2 test run.
PRIMARY_METRICS = ["J", "slot_fill", "unserved_critical", "dist_mean", "opt_gap_pct"]
METRIC_LABELS = {"J": "$J$", "E": "$E$", "S": "$S$", "G": "$G$", "min_f": r"$\min f$", "slot_fill": "Slot fill",
                 "unserved_critical": "Unserved crit.", "dist_mean": "Dist. (km)", "time_mean": "Time (min)",
                 "runtime_ms": "Runtime (ms)", "opt_gap_pct": "Gap (\\%)", "opt_gap_syn_pct": "Gap syn. (\\%)",
                 "slot_objective": "Slot obj."}
METHOD_LABELS = {
    "resqnet": "ResQNet", "resqnet_mcfp": "ResQNet + MCFP", "resqnet_neural": "ResQNet + neural",
    "resqnet_neural_knn": "ResQNet + neural (kNN)", "resqnet_neural_ungated": "ResQNet + neural (ungated)",
    "greedy_nearest": "Greedy nearest", "hungarian_distance": "Hungarian (distance)",
    "teacher_hungarian": "Hungarian (score)", "round_robin": "Round-robin", "greedy_delta_j": r"Greedy-$\Delta J$",
    "exact_mip": "Exact MIP", "exact_mip_syn": "Exact MIP (synergy)", "legacy_v1_neural": "v1 neural (legacy)",
    "resqnet_no_slots": "-- slots", "resqnet_no_synergy": "-- synergy", "resqnet_rounds1": "1 round",
    "resqnet_rounds2": "2 rounds", "resqnet_lambda0": r"eval. $\lambda=0$",
}
HIGHER_IS_BETTER = {
    "J": True, "E": True, "S": True, "G": False, "min_f": True, "slot_fill": True, "unserved_critical": False,
    "dist_mean": False, "dist_p90": False, "time_mean": False, "time_p90": False, "over_8min_share": False,
    "runtime_ms": False, "slot_objective": True, "slot_objective_syn": True, "opt_gap_pct": False, "opt_gap_syn_pct": False,
}
ONE_TO_ONE = {"hungarian_distance", "teacher_hungarian", "round_robin", "legacy_v1_neural"}


def load_raw(exp_dir: Path) -> pd.DataFrame:
    df = pd.read_csv(exp_dir / "raw.csv", dtype={"scenario_size": str, "sweep": str, "method": str, "metric": str},
                     keep_default_na=False, na_values={"value": ["nan", "NaN", ""]}, on_bad_lines="skip")
    df["sweep"] = df["sweep"].fillna("")
    df["seed"] = df["seed"].astype(int)
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    df = df.dropna(subset=["value"])
    # A task interrupted while its rows were written has no runtime_ms row, so --resume reruns it and appends
    # its rows again; keep one row per key so summary n and CIs are not inflated.
    key = ["experiment", "config_hash", *BY, "seed", "method", "metric"]
    return df.drop_duplicates(subset=key, keep="last").reset_index(drop=True)


def method_order(exp_dir: Path, df: pd.DataFrame) -> list[str]:
    info = exp_dir / "run_info.json"
    present = list(dict.fromkeys(df["method"]))
    if info.exists():
        cfg = json.loads(info.read_text(encoding="utf-8")).get("config", {})
        order = [m["name"] for m in cfg.get("methods", []) if m["name"] in present]
        return order + [m for m in present if m not in order]
    return present


def add_gap_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Derived per-seed optimality gaps against exact_mip (slot_objective) and exact_mip_syn (slot_objective_syn)."""
    out = [df]
    keys = ["experiment", "config_hash", *BY, "seed"]
    for ref, metric, name in (("exact_mip", "slot_objective", "opt_gap_pct"), ("exact_mip_syn", "slot_objective_syn", "opt_gap_syn_pct")):
        if ref not in set(df["method"]):
            continue
        status = df[(df["method"] == ref) & (df["metric"] == "mip_status")][keys + ["value"]].rename(columns={"value": "status"})
        opt = df[(df["method"] == ref) & (df["metric"] == metric)][keys + ["value"]].rename(columns={"value": "opt"})
        opt = opt.merge(status, on=keys, how="left")
        opt = opt[(opt["status"] == 0) & (opt["opt"] > 0)]
        vals = df[df["metric"] == metric].merge(opt[keys + ["opt"]], on=keys, how="inner")
        vals = vals.assign(metric=name, value=100.0 * (vals["opt"] - vals["value"]) / vals["opt"]).drop(columns="opt")
        out.append(vals)
    return pd.concat(out, ignore_index=True)


def run_tests(df: pd.DataFrame, reference: str = REFERENCE) -> pd.DataFrame:
    if reference not in set(df["method"]):
        return pd.DataFrame()
    parts = []
    for m in TEST_METRICS:
        if m not in set(df["metric"]):
            continue
        t = stats.paired_tests(df, reference=reference, metric=m, by=BY, higher_is_better=HIGHER_IS_BETTER.get(m, True))
        if not t.empty:
            parts.append(t)
    if not parts:
        return pd.DataFrame()
    tests = pd.concat(parts, ignore_index=True)
    # Holm within the confirmatory family (PRIMARY_METRICS) and, separately, within the exploratory rest.
    tests["family"] = ["confirmatory" if m in PRIMARY_METRICS else "exploratory" for m in tests["metric"]]
    tests["p_holm"] = float("nan")
    for fam, idx in tests.groupby("family").groups.items():
        tests.loc[idx, "p_holm"] = stats.holm(tests.loc[idx, "p_raw"].tolist())
    tests["significant"] = tests["p_holm"] < stats.DEFAULT_ALPHA
    return tests


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9.=-]+", "_", s).strip("_") or "all"


def write_tables(exp: str, exp_dir: Path, summary: pd.DataFrame, tests: pd.DataFrame, order: list[str]) -> list[str]:
    groups = summary[BY].drop_duplicates().values.tolist()
    if len(groups) > MAX_TABLE_GROUPS:
        return []
    tdir = exp_dir / "tables"
    tdir.mkdir(exist_ok=True)
    written = []
    metrics = GAP_TABLE_METRICS if "opt_gap_pct" in set(summary["metric"]) else TABLE_METRICS
    for size, sweep in groups:
        sub = summary[(summary["scenario_size"] == size) & (summary["sweep"] == sweep)]
        ms = [m for m in metrics if m in set(sub["metric"])]
        tag = f"{_slug(size)}_{_slug(sweep)}"
        cap = f"{exp}: {size}" + (f", {sweep}" if sweep else "") + ". Mean [95\\% bootstrap CI]; best in bold."
        tex = stats.to_latex_table(sub, ms, higher_is_better=HIGHER_IS_BETTER, method_order=[m for m in order if m in set(sub["method"])],
                                   method_labels=METHOD_LABELS, metric_labels=METRIC_LABELS, caption=cap,
                                   label=f"tab:{exp}-{tag}")
        p = tdir / f"{exp}_{tag}_summary.tex"
        p.write_text(tex, encoding="utf-8")
        written.append(p.name)
        if not tests.empty:
            ts = tests[(tests["scenario_size"] == size) & (tests["sweep"] == sweep) & tests["metric"].isin(TEST_TABLE_METRICS)]
            if not ts.empty:
                cap = (f"{exp}: {size}" + (f", {sweep}" if sweep else "") + f". Paired Wilcoxon, {REFERENCE} vs.\\ method; "
                       "$\\Delta$ = mean(reference $-$ method); Holm over all tests of the experiment.")
                p = tdir / f"{exp}_{tag}_tests.tex"
                p.write_text(stats.tests_to_latex(ts, caption=cap, label=f"tab:{exp}-{tag}-tests"), encoding="utf-8")
                written.append(p.name)
    return written


def sanity(df: pd.DataFrame, exp_dir: Path) -> dict:
    """Automatic checks; each entry is {'ok': bool, 'detail': str}."""
    checks = {}

    def metric(m, method=None):
        s = df[df["metric"] == m]
        return s if method is None else s[s["method"] == method]

    g = metric("opt_gap_pct")
    if not g.empty:
        worst = float(g["value"].min())
        checks["opt_gap_nonnegative"] = {"ok": worst >= -1e-6, "detail": f"min gap {worst:.6g}%"}
    g = metric("opt_gap_syn_pct")
    if not g.empty:
        worst = float(g["value"].min())
        checks["opt_gap_syn_nonnegative"] = {"ok": worst >= -1e-6, "detail": f"min gap {worst:.6g}%"}
    st = metric("mip_status")
    if not st.empty:
        n_bad = int((st["value"] != 0).sum())
        checks["mip_all_optimal"] = {"ok": n_bad == 0, "detail": f"{n_bad} MIP solves not proven optimal (excluded from gaps)"}
    gd = metric("n_pairs", "greedy_delta_j")
    if not gd.empty:
        empty = int((gd["value"] == 0).sum())
        gg = metric("G", "greedy_delta_j")
        checks["greedy_delta_j_not_degenerate"] = {
            "ok": empty == 0 and (gg.empty or float(gg["value"].mean()) < 0.99),
            "detail": f"{empty} empty assignments; mean G {float(gg['value'].mean()) if not gg.empty else float('nan'):.3f}"}
    for m in sorted(ONE_TO_ONE & set(df["method"])):
        mu = metric("max_units_per_incident", m)
        if not mu.empty:
            checks[f"{m}_one_to_one"] = {"ok": float(mu["value"].max()) <= 1.0, "detail": f"max units per incident {mu['value'].max():g}"}
    e = metric("J")
    if not e.empty:
        checks["J_in_range"] = {"ok": bool(((e["value"] >= -1e-9) & (e["value"] <= 1 + 1e-9)).all()),
                                "detail": f"J in [{e['value'].min():.4f}, {e['value'].max():.4f}]"}
    counts = df[df["metric"] == "runtime_ms"].groupby(["scenario_size", "sweep", "method"]).size()
    if not counts.empty:
        checks["balanced_design"] = {"ok": counts.nunique() == 1,
                                     "detail": f"seeds per (size, sweep, method): min {counts.min()}, max {counts.max()}"}
    skip = exp_dir / "skipped.csv"
    if skip.exists():
        sk = pd.read_csv(skip, keep_default_na=False)
        checks["skipped_or_failed"] = {"ok": not (sk["kind"] != "skipped").any(),
                                       "detail": "; ".join(f"{k}/{m}: {n}" for (k, m), n in sk.groupby(["kind", "method"]).size().items())}
    return checks


def analyze(exp_dir: Path, reference: str = REFERENCE) -> dict:
    exp = exp_dir.name
    df = add_gap_rows(load_raw(exp_dir))
    order = method_order(exp_dir, df)
    summary = stats.summarize(df, by=BY)
    summary.to_csv(exp_dir / "summary.csv", index=False)
    tests = run_tests(df, reference)
    tests.to_csv(exp_dir / "tests.csv", index=False)
    tables = write_tables(exp, exp_dir, summary, tests, order)
    checks = sanity(df, exp_dir)
    (exp_dir / "sanity.json").write_text(json.dumps(checks, indent=2), encoding="utf-8")
    print(f"[{exp}] {len(df)} rows, {df['seed'].nunique()} seeds, methods {order}")
    print(f"  summary.csv ({len(summary)} rows), tests.csv ({len(tests)} rows), {len(tables)} tables")
    for k, v in checks.items():
        print(f"  {'OK  ' if v['ok'] else 'FAIL'} {k}: {v['detail']}")
    return checks


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--experiment")
    g.add_argument("--all", action="store_true")
    ap.add_argument("--results-root", default=str(DEFAULT_ROOT))
    ap.add_argument("--reference", default=REFERENCE)
    args = ap.parse_args(argv)
    root = Path(args.results_root)
    dirs = sorted(p.parent for p in root.glob("*/raw.csv")) if args.all else [root / args.experiment]
    if not dirs:
        sys.exit(f"no raw.csv under {root}")
    failed = False
    for d in dirs:
        if not (d / "raw.csv").exists():
            sys.exit(f"{d / 'raw.csv'} not found; run experiments/run.py first")
        checks = analyze(d, args.reference)
        failed |= not all(v["ok"] for v in checks.values())
    if failed:
        print("Some sanity checks failed; see sanity.json before using these numbers.")


if __name__ == "__main__":
    main()
