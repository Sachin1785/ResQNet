"""Compare the Python simulator and ONE on the crosscheck scenario.

    uv run --project research python sos-mesh-research/one/crosscheck_compare.py \
        --python results/paper-mesh/python/crosscheck/raw.csv \
        --one results/paper-mesh/one/crosscheck/raw.csv \
        --out results/paper-mesh/crosscheck_compare

Both inputs are long-format raw.csv files (experiment, config_hash, sweep_param, sweep_value, seed, method,
metric, value). For every (method, metric) present in both, writes the mean and 95% bootstrap CI of the
mean per simulator (research/stats.py summarize), the difference ONE - Python (absolute and relative),
whether the two CIs overlap, and a Mann-Whitney U p-value (independent samples: seeds are not paired across
simulators because the random streams differ). Outputs <out>/compare.csv, compare.md and compare.tex.

Agreement is tested two ways (CI overlap and a non-significant MWU are NOT evidence of agreement):
  * Equivalence (TOST, Welch two one-sided t-tests) with a margin stated in advance: an absolute margin
    of --abs-margin (default 0.05) for ratio metrics (delivery_ratio*, buffer_occupancy_frac, dead_fraction_end)
    and a relative margin of --rel-margin (default 0.10, i.e. +-10% of the Python mean) for all others.
    `equivalent` = TOST p < 0.05.
  * Ranking agreement: for each metric, Kendall's tau between the two simulators' orderings of the methods
    (by mean). This is the "same trend" claim; written to <out>/ranking.csv.

The simulators should agree in trend and roughly in level, not exactly: their contact and transfer models
differ in detail (see sos-mesh-research/README.md, "Crosscheck" and "Deviations").
"""
from __future__ import annotations

import argparse
import math
import os
import sys

import pandas as pd
from scipy import stats as st

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, REPO)
from research.stats import summarize  # noqa: E402

DEFAULT_METRICS = [
    "delivery_ratio_p0", "delivery_ratio_p1", "delivery_ratio_p2", "delivery_ratio",
    "latency_median_s_p0", "latency_p90_s_p0", "latency_rmean_s_p0", "latency_t50_s_p0", "hops_mean", "transmissions",
    "tx_per_delivered", "tx_per_delivered_p0", "energy_mean_per_node", "buffer_occupancy_mean",
]


def load(path: str, experiment: str, label: str) -> pd.DataFrame:
    df = pd.read_csv(path, dtype={"sweep_param": str, "sweep_value": str, "seed": str})
    if "experiment" in df.columns and experiment:
        df = df[df["experiment"] == experiment]
    if "sweep_param" in df.columns:
        df = df[df["sweep_param"].fillna("none").isin(["none", ""])]
    if df.empty:
        raise SystemExit(f"{label}: no rows for experiment '{experiment}' in {path}")
    df = df.copy()
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    return df.dropna(subset=["value"])


RATIO_PREFIXES = ("delivery_ratio", "buffer_occupancy_frac", "dead_fraction_end")


def is_ratio(metric: str) -> bool:
    return metric.startswith(RATIO_PREFIXES)


def tost_p(x, y, margin: float) -> float:
    """Welch TOST p-value for |mean(x) - mean(y)| < margin (independent samples). NaN if undefined."""
    nx, ny = len(x), len(y)
    if nx < 2 or ny < 2 or not margin > 0:
        return math.nan
    vx, vy = x.var(ddof=1) / nx, y.var(ddof=1) / ny
    d = x.mean() - y.mean()
    se = math.sqrt(vx + vy)
    if se == 0:
        return 0.0 if abs(d) < margin else 1.0
    df = (vx + vy) ** 2 / ((vx ** 2) / (nx - 1) + (vy ** 2) / (ny - 1))
    p_lower = 1 - st.t.cdf((d + margin) / se, df)   # H0: d <= -margin
    p_upper = st.t.cdf((d - margin) / se, df)       # H0: d >= +margin
    return float(max(p_lower, p_upper))


def fmt(x, d=3):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "--"
    return f"{x:.{d}f}"


def tex_escape(s) -> str:
    return str(s).replace("_", r"\_")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--python", required=True, help="Python simulator raw.csv")
    ap.add_argument("--one", required=True, help="ONE raw.csv")
    ap.add_argument("--experiment", default="crosscheck")
    ap.add_argument("--metrics", default=",".join(DEFAULT_METRICS), help="comma list; 'all' = every common metric")
    ap.add_argument("--abs-margin", type=float, default=0.05, help="equivalence margin for ratio metrics")
    ap.add_argument("--rel-margin", type=float, default=0.10, help="relative equivalence margin for other metrics")
    ap.add_argument("--out", default=os.path.join(REPO, "results", "paper-mesh", "crosscheck_compare"))
    a = ap.parse_args()

    py = load(a.python, a.experiment, "python")
    one = load(a.one, a.experiment, "one")
    common = sorted(set(py["metric"]) & set(one["metric"]))
    metrics = common if a.metrics == "all" else [m for m in a.metrics.split(",") if m in common]
    methods = sorted(set(py["method"]) & set(one["method"]))
    only_one_side = sorted(set(py["method"]) ^ set(one["method"]))
    missing_metrics = [m for m in a.metrics.split(",") if a.metrics != "all" and m not in common]
    if not metrics or not methods:
        raise SystemExit(f"nothing to compare (common metrics {common}, common methods {methods})")

    sp = summarize(py[py["metric"].isin(metrics) & py["method"].isin(methods)])
    so = summarize(one[one["metric"].isin(metrics) & one["method"].isin(methods)])
    merged = sp.merge(so, on=["method", "metric"], suffixes=("_py", "_one"))
    rows = []
    for _, r in merged.iterrows():
        x = py[(py["method"] == r["method"]) & (py["metric"] == r["metric"])]["value"]
        y = one[(one["method"] == r["method"]) & (one["metric"] == r["metric"])]["value"]
        try:
            p = float(st.mannwhitneyu(x, y, alternative="two-sided").pvalue)
        except ValueError:
            p = math.nan
        diff = r["mean_one"] - r["mean_py"]
        rows.append({
            "method": r["method"], "metric": r["metric"],
            "n_py": int(r["n_py"]), "mean_py": r["mean_py"], "ci_lo_py": r["ci_lo_py"], "ci_hi_py": r["ci_hi_py"],
            "n_one": int(r["n_one"]), "mean_one": r["mean_one"], "ci_lo_one": r["ci_lo_one"], "ci_hi_one": r["ci_hi_one"],
            "diff": diff, "rel_diff": diff / abs(r["mean_py"]) if r["mean_py"] else math.nan,
            "ci_overlap": bool(r["ci_lo_py"] <= r["ci_hi_one"] and r["ci_lo_one"] <= r["ci_hi_py"]),
            "mannwhitney_p": p,
        })
        margin = a.abs_margin if is_ratio(r["metric"]) else a.rel_margin * abs(r["mean_py"])
        rows[-1].update({"eq_margin": margin, "tost_p": tost_p(y.to_numpy(float), x.to_numpy(float), margin)})
        rows[-1]["equivalent"] = bool(rows[-1]["tost_p"] < 0.05)
    out = pd.DataFrame(rows)
    out["metric"] = pd.Categorical(out["metric"], categories=metrics, ordered=True)
    out = out.sort_values(["metric", "method"]).reset_index(drop=True)
    os.makedirs(a.out, exist_ok=True)
    out.to_csv(os.path.join(a.out, "compare.csv"), index=False)

    rank_rows = []
    for m in metrics:
        sub = out[out["metric"] == m]
        if len(sub) >= 3:
            tau = st.kendalltau(sub["mean_py"], sub["mean_one"])
            rank_rows.append({"metric": m, "n_methods": len(sub), "kendall_tau": float(tau.statistic),
                              "p": float(tau.pvalue)})
    ranking = pd.DataFrame(rank_rows, columns=["metric", "n_methods", "kendall_tau", "p"])
    ranking.to_csv(os.path.join(a.out, "ranking.csv"), index=False)
    n_eq = int(out["equivalent"].sum())

    n_ov = int(out["ci_overlap"].sum())
    md = [f"# Crosscheck: Python simulator vs ONE ({a.experiment})", "",
          f"Inputs: `{a.python}` and `{a.one}`. Mean [95% bootstrap CI]; diff = ONE - Python.", ""]
    if only_one_side:
        md += [f"Methods in only one simulator (skipped): {', '.join(only_one_side)}", ""]
    if missing_metrics:
        md += [f"Requested metrics missing in one simulator (skipped): {', '.join(missing_metrics)}", ""]
    md += [f"Equivalence margins: +-{a.abs_margin} absolute for ratio metrics, +-{100 * a.rel_margin:.0f}% of the "
           "Python mean otherwise (TOST, alpha 0.05).", "",
           "| metric | method | Python | ONE | diff | rel. diff | CIs overlap | MWU p | margin | TOST p | equivalent |",
           "|---|---|---|---|---|---|---|---|---|---|---|"]
    for _, r in out.iterrows():
        md.append(f"| {r['metric']} | {r['method']} | {fmt(r['mean_py'])} [{fmt(r['ci_lo_py'])}, {fmt(r['ci_hi_py'])}] | "
                  f"{fmt(r['mean_one'])} [{fmt(r['ci_lo_one'])}, {fmt(r['ci_hi_one'])}] | {fmt(r['diff'])} | "
                  f"{fmt(100 * r['rel_diff'], 1)}% | {'yes' if r['ci_overlap'] else 'no'} | {fmt(r['mannwhitney_p'])} | "
                  f"{fmt(r['eq_margin'])} | {fmt(r['tost_p'])} | {'yes' if r['equivalent'] else 'no'} |")
    md += ["", f"CIs overlap in {n_ov} of {len(out)} (method, metric) pairs; "
           f"equivalent within the margin (TOST) in {n_eq} of {len(out)}.", "",
           "## Ranking agreement (Kendall tau of method means)", "", "| metric | methods | tau | p |", "|---|---|---|---|"]
    md += [f"| {r['metric']} | {r['n_methods']} | {fmt(r['kendall_tau'])} | {fmt(r['p'])} |" for _, r in ranking.iterrows()]
    with open(os.path.join(a.out, "compare.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")

    check, cross = r"\checkmark", r"$\times$"
    tex = [r"\begin{table}[t]", r"\centering", r"\small", r"\begin{tabular}{llccrc}", r"\toprule",
           r"Metric & Method & Python & ONE & $\Delta$ & Equiv. (TOST) \\", r"\midrule"]
    last = None
    for _, r in out.iterrows():
        if last is not None and r["metric"] != last:
            tex.append(r"\midrule")
        last = r["metric"]
        ov = check if r["equivalent"] else cross
        tex.append(f"{tex_escape(r['metric'])} & {tex_escape(r['method'])} & "
                   f"{fmt(r['mean_py'])} {{\\scriptsize [{fmt(r['ci_lo_py'])}, {fmt(r['ci_hi_py'])}]}} & "
                   f"{fmt(r['mean_one'])} {{\\scriptsize [{fmt(r['ci_lo_one'])}, {fmt(r['ci_hi_one'])}]}} & "
                   f"{fmt(r['diff'])} & {ov} \\\\")
    tex += [r"\bottomrule", r"\end{tabular}",
            r"\caption{Crosscheck of the Python simulator against ONE on the same scenario "
            r"(mean and 95\% bootstrap CI over seeds; equivalence by TOST within the stated margin).}",
            r"\label{tab:crosscheck}", r"\end{table}"]
    with open(os.path.join(a.out, "compare.tex"), "w", encoding="utf-8") as f:
        f.write("\n".join(tex) + "\n")
    print(f"wrote {a.out}/compare.csv, compare.md, compare.tex ({len(out)} rows, CIs overlap in {n_ov}, TOST-equivalent in {n_eq}), ranking.csv")


if __name__ == "__main__":
    main()
