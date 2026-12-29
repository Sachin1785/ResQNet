"""Shared statistics for the ResQNet papers (allocation and SOS mesh).

Input everywhere is a long-format table with at least the columns
    seed, method, metric, value
(plus any grouping columns such as experiment, scenario_size, protocol, sweep_value).
Paired tests pair rows by `seed` (and any `by` columns) between two methods.

Functions:
    bootstrap_ci(values, ...)                 percentile CI of the mean
    summarize(df, by)                         mean/std/median/CI per group x method x metric
    paired_tests(df, reference, metric, ...)  Wilcoxon signed-rank vs a reference method, Holm-corrected,
                                              rank-biserial effect size, win/tie/loss
    holm(pvalues)                             Holm-Bonferroni adjusted p-values
    to_latex_table(df, ...)                   booktabs table with best value in bold

Dependencies: numpy, pandas, scipy. No plotting here.
"""
from __future__ import annotations

import math
from typing import Iterable, Sequence

import numpy as np
import pandas as pd
from scipy import stats as _st

DEFAULT_B = 2000
DEFAULT_ALPHA = 0.05


def bootstrap_ci(values: Sequence[float], b: int = DEFAULT_B, alpha: float = DEFAULT_ALPHA, seed: int = 0) -> tuple[float, float]:
    """Percentile bootstrap CI of the mean. Returns (nan, nan) for empty input."""
    x = np.asarray([v for v in values if v is not None and not (isinstance(v, float) and math.isnan(v))], dtype=float)
    if x.size == 0:
        return (math.nan, math.nan)
    if x.size == 1:
        return (float(x[0]), float(x[0]))
    rng = np.random.default_rng(seed)
    means = rng.choice(x, size=(b, x.size), replace=True).mean(axis=1)
    return (float(np.quantile(means, alpha / 2)), float(np.quantile(means, 1 - alpha / 2)))


def summarize(df: pd.DataFrame, by: Iterable[str] = (), b: int = DEFAULT_B, alpha: float = DEFAULT_ALPHA) -> pd.DataFrame:
    """Mean, std, median, n and bootstrap CI for every (by..., method, metric)."""
    keys = [*by, "method", "metric"]
    rows = []
    for key, g in df.groupby(keys, sort=True):
        v = g["value"].astype(float).to_numpy()
        lo, hi = bootstrap_ci(v, b=b, alpha=alpha)
        rows.append({**dict(zip(keys, key if isinstance(key, tuple) else (key,))),
                     "n": int(v.size), "mean": float(np.mean(v)), "std": float(np.std(v, ddof=1)) if v.size > 1 else 0.0,
                     "median": float(np.median(v)), "ci_lo": lo, "ci_hi": hi})
    return pd.DataFrame(rows)


def holm(pvalues: Sequence[float]) -> list[float]:
    """Holm-Bonferroni step-down adjusted p-values (same order as input). NaN stays NaN."""
    p = np.asarray(pvalues, dtype=float)
    out = np.full_like(p, np.nan)
    idx = [i for i in range(len(p)) if not math.isnan(p[i])]
    order = sorted(idx, key=lambda i: p[i])
    m = len(order)
    running = 0.0
    for rank, i in enumerate(order):
        adj = min(1.0, (m - rank) * p[i])
        running = max(running, adj)
        out[i] = running
    return out.tolist()


def _rank_biserial(diff: np.ndarray) -> float:
    """Matched-pairs rank-biserial correlation for differences (zeros dropped). Positive: first > second."""
    d = diff[diff != 0]
    if d.size == 0:
        return 0.0
    ranks = _st.rankdata(np.abs(d))
    w_pos = ranks[d > 0].sum()
    w_neg = ranks[d < 0].sum()
    return float((w_pos - w_neg) / (w_pos + w_neg))


def paired_tests(df: pd.DataFrame, reference: str, metric: str, by: Iterable[str] = (),
                 higher_is_better: bool = True, tie_tol: float = 1e-9,
                 alternative: str = "two-sided") -> pd.DataFrame:
    """Reference method vs every other method on one metric, paired by seed within each `by` group.

    Holm correction is applied across all comparisons in the returned table (all groups x methods).
    `delta` = mean(reference - other); `r_rb` > 0 means the reference has larger values.
    win/tie/loss are from the reference's point of view, using `higher_is_better`.
    """
    by = list(by)
    sub = df[df["metric"] == metric]
    rows = []
    groups = sub.groupby(by, sort=True) if by else [((), sub)]
    for gkey, g in groups:
        wide = g.pivot_table(index="seed", columns="method", values="value", aggfunc="mean")
        if reference not in wide.columns:
            continue
        for other in wide.columns:
            if other == reference:
                continue
            pair = wide[[reference, other]].dropna()
            if pair.empty:
                continue
            diff = (pair[reference] - pair[other]).to_numpy(dtype=float)
            nz = diff[np.abs(diff) > tie_tol]
            if nz.size == 0:
                stat, p = 0.0, 1.0
            else:
                res = _st.wilcoxon(nz, alternative=alternative, zero_method="wilcox")
                stat, p = float(res.statistic), float(res.pvalue)
            better = diff > tie_tol if higher_is_better else diff < -tie_tol
            worse = diff < -tie_tol if higher_is_better else diff > tie_tol
            rows.append({**dict(zip(by, gkey if isinstance(gkey, tuple) else (gkey,))),
                         "metric": metric, "reference": reference, "other": other, "n": int(diff.size),
                         "ref_mean": float(pair[reference].mean()), "other_mean": float(pair[other].mean()),
                         "delta": float(diff.mean()),
                         "delta_pct": float(diff.mean() / abs(pair[other].mean()) * 100) if pair[other].mean() else math.nan,
                         # r_rb on the same non-tied differences the Wilcoxon test uses (float noise
                         # below tie_tol would otherwise give r_rb != 0 next to p = 1).
                         "W": stat, "p_raw": p, "r_rb": _rank_biserial(nz),
                         "win": int(better.sum()), "tie": int((~better & ~worse).sum()), "loss": int(worse.sum())})
    out = pd.DataFrame(rows)
    if not out.empty:
        out["p_holm"] = holm(out["p_raw"].tolist())
        out["significant"] = out["p_holm"] < DEFAULT_ALPHA
    return out


def _fmt(x: float, digits: int) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "--"
    return f"{x:.{digits}f}"


def to_latex_table(summary: pd.DataFrame, metrics: Sequence[str], higher_is_better: dict[str, bool] | None = None,
                   method_order: Sequence[str] | None = None, method_labels: dict[str, str] | None = None,
                   metric_labels: dict[str, str] | None = None, digits: int = 3, with_ci: bool = True,
                   caption: str = "", label: str = "") -> str:
    """Booktabs table: one row per method, one column per metric, 'mean [lo, hi]'; best mean in bold.

    `summary` is the output of `summarize` for a single group (filter `by` columns first).
    """
    higher_is_better = higher_is_better or {}
    method_labels = method_labels or {}
    metric_labels = metric_labels or {}
    methods = list(method_order) if method_order else sorted(summary["method"].unique())
    best = {}
    for m in metrics:
        s = summary[summary["metric"] == m].set_index("method")["mean"]
        if s.empty:
            continue
        best[m] = s.idxmax() if higher_is_better.get(m, True) else s.idxmin()
    cols = "l" + "c" * len(metrics)
    lines = [r"\begin{table}[t]", r"\centering", rf"\begin{{tabular}}{{{cols}}}", r"\toprule",
             "Method & " + " & ".join(metric_labels.get(m, m) for m in metrics) + r" \\", r"\midrule"]
    for meth in methods:
        cells = []
        for m in metrics:
            r = summary[(summary["method"] == meth) & (summary["metric"] == m)]
            if r.empty:
                cells.append("--")
                continue
            r = r.iloc[0]
            txt = _fmt(r["mean"], digits)
            if best.get(m) == meth:
                txt = rf"\textbf{{{txt}}}"
            if with_ci:
                txt += rf" {{\scriptsize [{_fmt(r['ci_lo'], digits)}, {_fmt(r['ci_hi'], digits)}]}}"
            cells.append(txt)
        lines.append(method_labels.get(meth, meth).replace("_", r"\_") + " & " + " & ".join(cells) + r" \\")
    lines += [r"\bottomrule", r"\end{tabular}"]
    if caption:
        lines.append(rf"\caption{{{caption}}}")
    if label:
        lines.append(rf"\label{{{label}}}")
    lines.append(r"\end{table}")
    return "\n".join(lines) + "\n"


def tests_to_latex(tests: pd.DataFrame, digits: int = 3, caption: str = "", label: str = "") -> str:
    """Booktabs table of paired_tests output."""
    lines = [r"\begin{table}[t]", r"\centering", r"\begin{tabular}{llrrrrl}", r"\toprule",
             r"vs. & Metric & $\Delta$ & $\Delta$\% & $p_{\mathrm{Holm}}$ & $r_{rb}$ & W/T/L \\", r"\midrule"]
    for _, t in tests.iterrows():
        p = t["p_holm"]
        ptxt = "<0.001" if p < 0.001 else _fmt(p, digits)
        lines.append(f"{str(t['other']).replace('_', chr(92) + '_')} & {str(t['metric']).replace('_', chr(92) + '_')} & "
                     f"{_fmt(t['delta'], digits)} & {_fmt(t['delta_pct'], 1)} & {ptxt} & {_fmt(t['r_rb'], 2)} & "
                     f"{int(t['win'])}/{int(t['tie'])}/{int(t['loss'])} \\\\")
    lines += [r"\bottomrule", r"\end{tabular}"]
    if caption:
        lines.append(rf"\caption{{{caption}}}")
    if label:
        lines.append(rf"\label{{{label}}}")
    lines.append(r"\end{table}")
    return "\n".join(lines) + "\n"
