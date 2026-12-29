"""Analyse the SOS mesh simulator experiments: summaries, paired tests, LaTeX tables and PDF figures.

    uv run --project research python sim/mesh/analyze.py \
        [--root results/paper-mesh/python] [--out results/paper-mesh/analysis] \
        [--experiments main congestion ...] [--bootstrap 2000]

Input (written by sim/mesh/run_experiments.py), per experiment folder `<root>/<experiment>/`:
  raw.csv        experiment, config_hash, sweep_param, sweep_value, seed, method, metric, value
  latencies.csv  (optional) one row per created bundle; delivered_s/latency_s/hops empty if undelivered
  run_info.json  (optional) run metadata

Output in `<out>/`:
  summary_<exp>.csv       mean/std/median/bootstrap CI per sweep value x method x metric (research.stats)
  tests_<exp>.csv         paired Wilcoxon vs `resqnet` per sweep value; Holm correction per metric family
  tables/*.tex            booktabs tables (results and tests)
  figures/*.pdf           headline scatter, latency CDFs, per-priority delivery, energy/lifetime,
                          sweep plots, ablation deltas
  README_generated.md     list of produced files and run counts found

Nothing here invents numbers: every value comes from the CSVs; missing data is skipped with a note.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import zlib

import numpy as np
import pandas as pd

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO not in sys.path:
    sys.path.insert(0, REPO)
from research.stats import (bootstrap_ci, paired_tests, summarize, tests_to_latex,  # noqa: E402
                            to_latex_table)

REFERENCE = "resqnet"
PROTOCOL_ORDER = ["resqnet", "epidemic", "flood_hop", "spray_wait", "prophet", "maxprop", "direct", "gossip_v1"]
ABLATION_SWITCHES = ["priorities", "copy_budget", "gateway_score", "priority_buffer", "battery_roles",
                     "adaptive_density", "duty_cycle", "acks"]
# Okabe-Ito (colour-blind safe), one fixed colour per protocol.
OKABE_ITO = {"resqnet": "#D55E00", "epidemic": "#0072B2", "flood_hop": "#56B4E9", "spray_wait": "#009E73",
             "prophet": "#CC79A7", "maxprop": "#E69F00", "direct": "#000000", "gossip_v1": "#999999"}
# Paul Tol "muted" for everything else (ablation variants, +prio baselines, unknown names).
EXTRA = ["#332288", "#88CCEE", "#44AA99", "#117733", "#999933", "#DDCC77", "#CC6677", "#882255", "#AA4499"]
MARKERS = "osD^vP*Xh<>"
LABELS = {"resqnet": "ResQNet", "epidemic": "Epidemic", "flood_hop": "Flood (TTL 5)", "spray_wait": "Spray-and-Wait",
          "prophet": "PRoPHET", "maxprop": "MaxProp", "direct": "Direct", "gossip_v1": "Gossip v1"}
METRIC_LABELS = {"delivery_ratio": "Delivery ratio", "delivery_ratio_p0": "P0 delivery ratio",
                 "delivery_ratio_p1": "P1 delivery ratio", "delivery_ratio_p2": "P2 delivery ratio",
                 "latency_median_s_p0": "P0 median latency, delivered only (s)",
                 "latency_rmean_s_p0": "P0 restricted mean latency (s)", "latency_t50_s_p0": "P0 time to 50% delivered (s)", "tx_per_delivered": "Tx per delivered bundle",
                 "tx_per_delivered_p0": "Tx per delivered P0", "energy_mean_per_node": "Energy per node (units)",
                 "lifetime_10_s": "Time to 10% dead (s)", "lifetime_50_s": "Time to 50% dead (s)",
                 "dead_fraction_end": "Dead fraction at end"}
TEST_METRICS = ["delivery_ratio", "delivery_ratio_p0", "latency_rmean_s_p0", "latency_t50_s_p0", "tx_per_delivered",
                "energy_mean_per_node", "lifetime_10_s"]
TABLE_METRICS = ["delivery_ratio_p0", "delivery_ratio", "latency_rmean_s_p0", "latency_median_s_p0", "tx_per_delivered",
                 "energy_mean_per_node"]
TABLE_EXPERIMENTS = ["main", "congestion", "crosscheck", "main_priority_baselines", "sensitivity_p0_awake", "ablation", "ablation_congestion",
                     "legacy_oracle"]
ABLATION_EXPERIMENTS = ("ablation", "ablation_congestion")
SWEEP_METRICS = ["delivery_ratio_p0", "latency_rmean_s_p0", "tx_per_delivered", "energy_mean_per_node"]
ABLATION_METRICS = SWEEP_METRICS
HIGHER_IS_BETTER_EXACT = {"lifetime_10_s", "lifetime_50_s", "battery_mean_end"}

PRODUCED: list[str] = []


def higher_is_better(metric: str) -> bool:
    return metric.startswith(("delivery_ratio", "delivered")) or metric in HIGHER_IS_BETTER_EXACT


def note(msg: str) -> None:
    print(f"[analyze] {msg}")


def label(method: str) -> str:
    if method in LABELS:
        return LABELS[method]
    if method.startswith(REFERENCE + "-no_"):
        return "w/o " + method[len(REFERENCE) + 4:].replace("_", " ")
    base, _, suffix = method.partition("+")
    return f"{LABELS.get(base, base)} + {suffix}" if suffix else method


def colour(method: str) -> str:
    if method in OKABE_ITO:
        return OKABE_ITO[method]
    if method.startswith(REFERENCE + "-no_"):
        sw = method[len(REFERENCE) + 4:]
        if sw in ABLATION_SWITCHES:
            return EXTRA[ABLATION_SWITCHES.index(sw) % len(EXTRA)]
    base = method.partition("+")[0]
    if base in OKABE_ITO and base != method:
        return OKABE_ITO[base]
    return EXTRA[zlib.crc32(method.encode()) % len(EXTRA)]


def marker(method: str) -> str:
    base = method.partition("+")[0]
    if base in PROTOCOL_ORDER:
        return MARKERS[PROTOCOL_ORDER.index(base)]
    return MARKERS[zlib.crc32(method.encode()) % len(MARKERS)]


def method_order(methods) -> list[str]:
    methods = list(dict.fromkeys(methods))

    def key(m):
        base = m.partition("+")[0]
        if m == REFERENCE:
            return (0, 0, m)
        if m.startswith(REFERENCE + "-no_"):
            sw = m[len(REFERENCE) + 4:]
            return (1, ABLATION_SWITCHES.index(sw) if sw in ABLATION_SWITCHES else 99, m)
        if base in PROTOCOL_ORDER:
            return (2, PROTOCOL_ORDER.index(base), m)
        return (3, 0, m)
    return sorted(methods, key=key)


def save(fig, out: str, name: str) -> None:
    path = os.path.join(out, "figures", name)
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    PRODUCED.append(os.path.relpath(path, out))


def write_text(out: str, rel: str, text: str) -> None:
    path = os.path.join(out, rel)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    PRODUCED.append(rel)


# ------------------------------------------------------------------ loading
def load_raw(exp_dir: str) -> pd.DataFrame | None:
    path = os.path.join(exp_dir, "raw.csv")
    if not os.path.exists(path):
        return None
    df = pd.read_csv(path, dtype={"sweep_value": str, "sweep_param": str, "method": str, "metric": str,
                                  "config_hash": str, "experiment": str})
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    df = df.dropna(subset=["value"])
    df["sweep_param"] = df["sweep_param"].fillna("none")
    df["sweep_value"] = df["sweep_value"].fillna("default")
    return df


def load_latencies(exp_dir: str) -> pd.DataFrame | None:
    path = os.path.join(exp_dir, "latencies.csv")
    if not os.path.exists(path):
        return None
    df = pd.read_csv(path, dtype={"sweep_value": str, "method": str, "priority": str})
    df["latency_s"] = pd.to_numeric(df["latency_s"], errors="coerce")
    return df


def sweep_order(values) -> tuple[list[str], bool]:
    """Distinct sweep values in display order, and whether they are all numeric."""
    vals = list(dict.fromkeys(values))
    try:
        nums = [float(v) for v in vals]
        return [v for _, v in sorted(zip(nums, vals))], True
    except (TypeError, ValueError):
        return vals, False


def ci_err(row) -> tuple[float, float]:
    return max(0.0, row["mean"] - row["ci_lo"]), max(0.0, row["ci_hi"] - row["mean"])


# ------------------------------------------------------------------ tables and tests
def run_tests(exp: str, df: pd.DataFrame, out: str) -> pd.DataFrame:
    if REFERENCE not in set(df["method"]):
        note(f"{exp}: no '{REFERENCE}' runs, skipping paired tests")
        return pd.DataFrame()
    ref_seeds = df[df["method"] == REFERENCE].groupby("sweep_value")["seed"].nunique()
    keep = ref_seeds[ref_seeds >= 2].index
    sub = df[df["sweep_value"].isin(keep)]
    if sub.empty:
        note(f"{exp}: fewer than 2 seeds per sweep value, skipping paired tests")
        return pd.DataFrame()
    frames = []
    for metric in TEST_METRICS:
        if metric not in set(sub["metric"]):
            continue
        t = paired_tests(sub, REFERENCE, metric, by=["sweep_value"], higher_is_better=higher_is_better(metric))
        if not t.empty:
            frames.append(t)
    if not frames:
        return pd.DataFrame()
    tests = pd.concat(frames, ignore_index=True)
    tests["holm_family"] = "metric"  # Holm is applied across sweep values x methods within one metric
    tests.to_csv(os.path.join(out, f"tests_{exp}.csv"), index=False)
    PRODUCED.append(f"tests_{exp}.csv")
    order, _ = sweep_order(tests["sweep_value"])
    for sv in order:
        t = tests[tests["sweep_value"] == sv]
        suffix = "" if len(order) == 1 else f"_{sv}"
        cap = f"Paired Wilcoxon signed-rank tests vs ResQNet ({exp}" + ("" if len(order) == 1 else f", {sv}") + \
              "); Holm-corrected per metric; $\\Delta$ = ResQNet $-$ other."
        write_text(out, f"tables/tests_{exp}{suffix}.tex",
                   tests_to_latex(t, caption=cap.replace("_", r"\_"), label=f"tab:mesh-tests-{exp}{suffix}"))
    return tests


def write_tables(exp: str, summary: pd.DataFrame, out: str) -> None:
    order, _ = sweep_order(summary["sweep_value"])
    metrics = [m for m in TABLE_METRICS if m in set(summary["metric"])]
    if not metrics:
        return
    for sv in order:
        s = summary[summary["sweep_value"] == sv]
        suffix = "" if len(order) == 1 else f"_{sv}"
        tex = to_latex_table(s, metrics, higher_is_better={m: higher_is_better(m) for m in metrics},
                             method_order=method_order(s["method"]),
                             method_labels={m: label(m) for m in s["method"].unique()},
                             metric_labels={m: METRIC_LABELS.get(m, m) for m in metrics},
                             caption=f"SOS mesh results, experiment {exp}".replace("_", r"\_")
                             + " (mean and 95\\% bootstrap CI over seeds).",
                             label=f"tab:mesh-{exp}{suffix}")
        write_text(out, f"tables/results_{exp}{suffix}.tex", tex)


# ------------------------------------------------------------------ figures
def fig_headline(summary: pd.DataFrame, out: str, exp: str) -> None:
    for ymetric in ("delivery_ratio_p0", "delivery_ratio"):
        xs = summary[summary["metric"] == "tx_per_delivered"].set_index("method")
        ys = summary[summary["metric"] == ymetric].set_index("method")
        methods = [m for m in method_order(summary["method"]) if m in xs.index and m in ys.index]
        if not methods:
            note(f"{exp}: no tx_per_delivered/{ymetric}, skipping headline scatter")
            continue
        fig, ax = plt.subplots(figsize=(5.0, 3.6))
        for m in methods:
            x, y = xs.loc[m], ys.loc[m]
            ax.errorbar(x["mean"], y["mean"], xerr=[[ci_err(x)[0]], [ci_err(x)[1]]],
                        yerr=[[ci_err(y)[0]], [ci_err(y)[1]]], fmt=marker(m), color=colour(m), ms=6, capsize=2,
                        label=label(m))
            ax.annotate(label(m), (x["mean"], y["mean"]), textcoords="offset points", xytext=(5, 4), fontsize=7)
        if xs.loc[methods, "mean"].min() > 0:
            ax.set_xscale("log")
        ax.set_xlabel("Transmissions per delivered bundle")
        ax.set_ylabel(METRIC_LABELS[ymetric])
        ax.grid(alpha=0.3)
        save(fig, out, f"headline_{exp}_{ymetric}.pdf")


def fig_latency_cdf(lat: pd.DataFrame | None, out: str, exp: str, priority: str = "P0") -> None:
    if lat is None or lat.empty:
        note(f"{exp}: no latencies.csv, skipping latency CDF")
        return
    sub = lat[lat["priority"] == priority]
    if sub.empty:
        return
    fig, ax = plt.subplots(figsize=(5.0, 3.4))
    for m in method_order(sub["method"]):
        g = sub[sub["method"] == m]
        n = len(g)
        d = np.sort(g["latency_s"].dropna().to_numpy(dtype=float))
        if n == 0:
            continue
        x = np.concatenate([[0.0], d])
        y = np.concatenate([[0.0], np.arange(1, d.size + 1) / n])  # censored bundles never reach the curve
        ax.step(x, y, where="post", color=colour(m), label=label(m), lw=1.4)
    ax.set_xlabel(f"{priority} latency (s)")
    ax.set_ylabel(f"Fraction of created {priority} bundles delivered")
    ax.set_ylim(0, 1.02)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=7, loc="lower right")
    save(fig, out, f"latency_cdf_{priority.lower()}_{exp}.pdf")


def fig_priority_bars(summary: pd.DataFrame, out: str, exp: str) -> None:
    metrics = [m for m in ("delivery_ratio_p0", "delivery_ratio_p1", "delivery_ratio_p2") if m in set(summary["metric"])]
    if not metrics:
        return
    methods = method_order(summary["method"])
    width = 0.8 / len(methods)
    fig, ax = plt.subplots(figsize=(max(5.0, 0.5 * len(methods) * len(metrics)), 3.4))
    for i, m in enumerate(methods):
        rows = [summary[(summary["method"] == m) & (summary["metric"] == k)] for k in metrics]
        means = [r.iloc[0]["mean"] if not r.empty else np.nan for r in rows]
        errs = np.array([ci_err(r.iloc[0]) if not r.empty else (0, 0) for r in rows]).T
        ax.bar(np.arange(len(metrics)) + (i - (len(methods) - 1) / 2) * width, means, width, yerr=errs,
               color=colour(m), label=label(m), capsize=1.5, error_kw={"lw": 0.8})
    ax.set_xticks(np.arange(len(metrics)), [k[-2:].upper() for k in metrics])
    ax.set_ylabel("Delivery ratio")
    ax.set_ylim(0, 1.05)
    ax.grid(axis="y", alpha=0.3)
    ax.legend(fontsize=7, ncol=2, loc="lower left")
    save(fig, out, f"delivery_per_priority_{exp}.pdf")


def bar_panel(ax, summary: pd.DataFrame, metric: str, methods: list[str]) -> bool:
    s = summary[summary["metric"] == metric].set_index("method")
    ms = [m for m in methods if m in s.index]
    if not ms:
        ax.set_visible(False)
        return False
    errs = np.array([ci_err(s.loc[m]) for m in ms]).T
    ax.bar(range(len(ms)), [s.loc[m, "mean"] for m in ms], yerr=errs, color=[colour(m) for m in ms], capsize=2)
    ax.set_xticks(range(len(ms)), [label(m) for m in ms], rotation=45, ha="right", fontsize=7)
    ax.set_ylabel(METRIC_LABELS.get(metric, metric))
    ax.grid(axis="y", alpha=0.3)
    return True


def fig_lifetime(summary: pd.DataFrame, out: str, exp: str) -> None:
    methods = method_order(summary["method"])
    fig, axes = plt.subplots(1, 4, figsize=(13, 3.4))
    bar_panel(axes[0], summary, "energy_mean_per_node", methods)
    for ax, metric in zip(axes[1:3], ("lifetime_10_s", "lifetime_50_s")):
        if not bar_panel(ax, summary, metric, methods):
            continue
        cens = summary[summary["metric"] == metric.replace("_s", "_censored")].set_index("method")
        life = summary[summary["metric"] == metric].set_index("method")
        for i, m in enumerate([m for m in methods if m in life.index]):
            if m in cens.index and cens.loc[m, "mean"] > 0:  # fraction of seeds with no crossing before the end
                ax.annotate(f"{cens.loc[m, 'mean']:.0%} cens.", (i, life.loc[m, "ci_hi"]), ha="center",
                            va="bottom", fontsize=6)
    bar_panel(axes[3], summary, "dead_fraction_end", methods)
    fig.tight_layout()
    save(fig, out, f"energy_lifetime_{exp}.pdf")


def fig_sweep(exp: str, summary: pd.DataFrame, out: str) -> None:
    param = summary["sweep_param"].iloc[0]
    order, numeric = sweep_order(summary["sweep_value"])
    metrics = [m for m in SWEEP_METRICS if m in set(summary["metric"])]
    if not metrics or len(order) < 2 and numeric:
        note(f"{exp}: nothing to plot for sweep")
        return
    methods = method_order(summary["method"])
    fig, axes = plt.subplots(1, len(metrics), figsize=(3.4 * len(metrics), 3.2), squeeze=False)
    for ax, metric in zip(axes[0], metrics):
        s = summary[summary["metric"] == metric]
        for i, m in enumerate(methods):
            g = s[s["method"] == m].set_index("sweep_value").reindex(order)
            if g["mean"].isna().all():
                continue
            if numeric:
                x = [float(v) for v in order]
                ax.plot(x, g["mean"], marker=marker(m), ms=4, color=colour(m), label=label(m), lw=1.3)
                ax.fill_between(x, g["ci_lo"], g["ci_hi"], color=colour(m), alpha=0.15, lw=0)
            else:
                w = 0.8 / len(methods)
                pos = np.arange(len(order)) + (i - (len(methods) - 1) / 2) * w
                err = np.array([[max(0, a - b), max(0, c - a)] for a, b, c in
                                zip(g["mean"].fillna(0), g["ci_lo"].fillna(0), g["ci_hi"].fillna(0))]).T
                ax.bar(pos, g["mean"], w, yerr=err, color=colour(m), label=label(m), capsize=1.5)
        if not numeric:
            ax.set_xticks(np.arange(len(order)), order)
        ax.set_xlabel(param)
        ax.set_ylabel(METRIC_LABELS.get(metric, metric))
        if metric.startswith("tx_per") and numeric and (s["mean"] > 0).all():
            ax.set_yscale("log")
        ax.grid(alpha=0.3)
    handles, labels_ = axes[0][0].get_legend_handles_labels()
    fig.legend(handles, labels_, loc="upper center", ncol=min(8, len(labels_)), fontsize=7, bbox_to_anchor=(0.5, 1.08))
    fig.tight_layout()
    save(fig, out, f"sweep_{exp}.pdf")


def fig_ablation(df: pd.DataFrame, out: str, b: int, exp: str = "ablation") -> None:
    metrics = [m for m in ABLATION_METRICS if m in set(df["metric"])]
    variants = [m for m in method_order(df["method"]) if m != REFERENCE]
    if REFERENCE not in set(df["method"]) or not metrics or not variants:
        note("ablation: missing reference/variants, skipping deltas")
        return
    fig, axes = plt.subplots(1, len(metrics), figsize=(3.3 * len(metrics), 0.35 * len(variants) + 1.4),
                             sharey=True, squeeze=False)
    for ax, metric in zip(axes[0], metrics):
        wide = df[df["metric"] == metric].pivot_table(index=["sweep_value", "seed"], columns="method",
                                                      values="value", aggfunc="mean")
        means, errs = [], []
        for v in variants:
            if v not in wide.columns:
                means.append(np.nan)
                errs.append((0, 0))
                continue
            d = (wide[v] - wide[REFERENCE]).dropna().to_numpy(dtype=float)
            mu = float(d.mean()) if d.size else np.nan
            lo, hi = bootstrap_ci(d, b=b)
            means.append(mu)
            errs.append((0, 0) if math.isnan(mu) else (max(0, mu - lo), max(0, hi - mu)))
        y = np.arange(len(variants))
        ax.barh(y, means, xerr=np.array(errs).T, color=[colour(v) for v in variants], capsize=2)
        ax.axvline(0, color="k", lw=0.8)
        ax.set_yticks(y, [label(v) for v in variants], fontsize=7)
        ax.set_xlabel(f"\u0394 {METRIC_LABELS.get(metric, metric)}\n(variant \u2212 ResQNet)", fontsize=8)
        ax.grid(axis="x", alpha=0.3)
    axes[0][0].invert_yaxis()
    fig.tight_layout()
    save(fig, out, f"ablation_deltas_{exp}.pdf")


# ------------------------------------------------------------------ driver
def analyse(exp: str, exp_dir: str, out: str, b: int, report: list[str]) -> None:
    df = load_raw(exp_dir)
    if df is None or df.empty:
        note(f"{exp}: no raw.csv or empty, skipped")
        return
    lat = load_latencies(exp_dir)
    runs = df[["sweep_value", "seed", "method"]].drop_duplicates()
    order, _ = sweep_order(df["sweep_value"])
    report.append(f"| {exp} | {df['sweep_param'].iloc[0]} | {', '.join(order)} | "
                  f"{', '.join(method_order(df['method']))} | {runs['seed'].nunique()} | {len(runs)} |")
    summary = summarize(df, by=["sweep_param", "sweep_value"], b=b)
    summary.to_csv(os.path.join(out, f"summary_{exp}.csv"), index=False)
    PRODUCED.append(f"summary_{exp}.csv")
    run_tests(exp, df, out)
    kind = exp[:-len("-field")] if exp.endswith("-field") else exp   # runs with --field-params
    if kind in TABLE_EXPERIMENTS:
        write_tables(exp, summary, out)
    if kind in ("main", "main_priority_baselines", "crosscheck", "legacy_oracle"):
        fig_headline(summary, out, exp)
    if kind in ("main", "congestion", "ablation_congestion", "crosscheck"):
        fig_latency_cdf(lat, out, exp, "P0")
        fig_priority_bars(summary, out, exp)
    if kind == "lifetime":
        fig_lifetime(summary, out, exp)
    if kind in ABLATION_EXPERIMENTS:
        fig_ablation(df, out, b, exp)
    if (df["sweep_param"] != "none").any() and len(order) > 1:
        fig_sweep(exp, summary, out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=os.path.join("results", "paper-mesh", "python"))
    ap.add_argument("--out", default=os.path.join("results", "paper-mesh", "analysis"))
    ap.add_argument("--experiments", nargs="*", default=None, help="only these experiment folders")
    ap.add_argument("--bootstrap", type=int, default=2000, help="bootstrap resamples for CIs")
    a = ap.parse_args()
    if not os.path.isdir(a.root):
        sys.exit(f"no results folder {a.root}; run sim/mesh/run_experiments.py first")
    os.makedirs(os.path.join(a.out, "figures"), exist_ok=True)
    os.makedirs(os.path.join(a.out, "tables"), exist_ok=True)
    plt.rcParams.update({"font.size": 8, "axes.spines.top": False, "axes.spines.right": False, "pdf.fonttype": 42})
    exps = sorted(d for d in os.listdir(a.root) if os.path.isdir(os.path.join(a.root, d)))
    if a.experiments:
        missing = [e for e in a.experiments if e not in exps]
        for e in missing:
            note(f"{e}: folder not found, skipped")
        exps = [e for e in exps if e in a.experiments]
    report = ["| Experiment | Sweep | Values | Methods | Seeds | Runs |", "|---|---|---|---|---|---|"]
    infos = {}
    for exp in exps:
        exp_dir = os.path.join(a.root, exp)
        info_path = os.path.join(exp_dir, "run_info.json")
        if os.path.exists(info_path):
            try:
                with open(info_path, encoding="utf-8") as f:
                    infos[exp] = json.load(f)
            except (OSError, ValueError):
                note(f"{exp}: unreadable run_info.json")
        try:
            analyse(exp, exp_dir, a.out, a.bootstrap, report)
        except Exception as e:  # keep going: one broken experiment must not block the others
            note(f"{exp}: analysis failed ({type(e).__name__}: {e})")
    lines = ["# Generated analysis (do not edit; produced by sim/mesh/analyze.py)", "",
             f"Input: `{a.root}`. Bootstrap resamples: {a.bootstrap}. Reference for paired tests: `{REFERENCE}`.",
             "Holm correction is applied per metric across all sweep values and methods of an experiment.", "",
             "## Experiments found", "", *report, ""]
    if infos:
        lines += ["## Run info", ""]
        for exp, info in infos.items():
            keys = {k: info[k] for k in ("config_hash", "git_commit", "seeds", "started", "finished") if k in info}
            lines.append(f"- {exp}: `{json.dumps(keys)}`")
        lines.append("")
    main_summary = os.path.join(a.out, "summary_main.csv")
    if os.path.exists(main_summary):
        s = pd.read_csv(main_summary)
        s = s[s["metric"].isin(TABLE_METRICS)]
        if not s.empty:
            lines += ["## main (computed from data)", "", "| Method | " + " | ".join(TABLE_METRICS) + " |",
                      "|---" * (len(TABLE_METRICS) + 1) + "|"]
            for m in method_order(s["method"]):
                cells = []
                for k in TABLE_METRICS:
                    r = s[(s["method"] == m) & (s["metric"] == k)]
                    cells.append("--" if r.empty else
                                 f"{r.iloc[0]['mean']:.3f} [{r.iloc[0]['ci_lo']:.3f}, {r.iloc[0]['ci_hi']:.3f}]")
                lines.append(f"| {m} | " + " | ".join(cells) + " |")
            lines.append("")
    lines += ["## Files", ""] + [f"- `{p}`" for p in PRODUCED + ["README_generated.md"]]
    with open(os.path.join(a.out, "README_generated.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    note(f"wrote {len(PRODUCED) + 1} files to {a.out}")


if __name__ == "__main__":
    main()
