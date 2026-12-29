"""Paper figures (PDF) for the v2 allocation experiments.

    python experiments/plots.py --all                  # every experiment that has summary.csv
    python experiments/plots.py --experiment main

Run experiments/analyze.py first (it writes summary.csv and the derived gap rows are recomputed here from
raw.csv). Figures go to results/paper-allocation/<experiment>/figures/*.pdf:

    main                 fig_main_bars.pdf (J, slot fill, unserved critical, distance by size, 95 % CI),
                         fig_dist_vs_J.pdf (mean distance vs mean J per method, one panel per size)
    ablation             fig_ablation_deltas.pdf (paired mean difference variant - resqnet, 95 % bootstrap CI)
    sensitivity_lambda   fig_lambda.pdf (J and E vs lambda)
    sensitivity_weights  fig_weights.pdf (mean J of resqnet over the weight simplex; resqnet - teacher)
    road_closures        fig_closures.pdf (J and distance vs closure fraction; solid informed, dashed stale)
    surge                fig_surge.pdf (uniform vs surge, per method)
    scaling              fig_scaling.pdf (median runtime vs U, log-log, IQR band)
    optimality_gap       fig_opt_gap.pdf (distribution of the per-seed optimality gap per method)
    neural               fig_neural.pdf (J and slot objective per method; per-seed neural vs teacher J)

Colours follow the method (config order, fixed categorical slots); static figures, so axis and direct
labels stand in for a table view.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE_ROOT = HERE.parent
REPO_ROOT = MODULE_ROOT.parent
for p in (str(MODULE_ROOT), str(REPO_ROOT), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402

from analyze import BY, DEFAULT_ROOT, METHOD_LABELS, add_gap_rows, load_raw, method_order  # noqa: E402
from research import stats  # noqa: E402

# Categorical slots in fixed order (validated default palette, light mode).
SLOTS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
EXTRA = "#8c8c8c"  # 9th+ methods fold into one neutral (never a generated hue)
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"
SEQ = LinearSegmentedColormap.from_list("seq_blue", ["#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"])
DIV = LinearSegmentedColormap.from_list("div", ["#1757ac", "#84b9f3", "#efefef", "#f3a3a3", "#c42f30"])
MARKERS = ["o", "s", "D", "^", "v", "P", "X", "*"]

plt.rcParams.update({
    "font.size": 8, "axes.labelsize": 8, "axes.titlesize": 9, "legend.fontsize": 7, "xtick.labelsize": 7,
    "ytick.labelsize": 7, "axes.edgecolor": TEXT2, "axes.labelcolor": TEXT, "xtick.color": TEXT2,
    "ytick.color": TEXT2, "text.color": TEXT, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "axes.axisbelow": True,
    "lines.linewidth": 1.5, "pdf.fonttype": 42, "savefig.bbox": "tight",
})
METRIC_TITLE = {"J": "J (higher is better)", "E": "Efficiency E", "slot_fill": "Slot fill",
                "unserved_critical": "Unserved critical incidents", "dist_mean": "Mean response distance (km)",
                "runtime_ms": "Runtime (ms)", "slot_objective": "Slot objective", "opt_gap_pct": "Optimality gap (%)",
                "opt_gap_syn_pct": "Optimality gap, synergy objective (%)", "time_mean": "Mean response time (min)"}


def colors_for(methods):
    return {m: (SLOTS[k] if k < len(SLOTS) else EXTRA) for k, m in enumerate(methods)}


def label(m):
    return METHOD_LABELS.get(m, m).replace(r"$\Delta J$", "ΔJ").replace("$", "").replace("\\lambda", "λ")


def parse_sweep(s: str) -> dict:
    out = {}
    for part in (s or "").split("|"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k] = v
    return out


def size_key(s: str):
    u, i = s.split("x")
    return (int(u), int(i))


def save(fig, out: Path, name: str):
    out.mkdir(parents=True, exist_ok=True)
    fig.savefig(out / name)
    plt.close(fig)
    print(f"  wrote {out / name}")


def get(summary, metric, method=None, **eq):
    s = summary[summary["metric"] == metric]
    if method is not None:
        s = s[s["method"] == method]
    for k, v in eq.items():
        s = s[s[k] == v]
    return s


def grouped_bars(ax, summary, metric, groups, group_col, methods, cols):
    n = len(methods)
    width = 0.8 / max(n, 1)
    x = np.arange(len(groups))
    for k, m in enumerate(methods):
        s = get(summary, metric, m).set_index(group_col)
        mean = np.array([s["mean"].get(g, np.nan) for g in groups])
        lo = np.array([s["ci_lo"].get(g, np.nan) for g in groups])
        hi = np.array([s["ci_hi"].get(g, np.nan) for g in groups])
        ax.bar(x + (k - (n - 1) / 2) * width, mean, width * 0.92, color=cols[m], edgecolor="white", linewidth=0.8,
               label=label(m))
        ax.errorbar(x + (k - (n - 1) / 2) * width, mean, yerr=[mean - lo, hi - mean], fmt="none", ecolor=TEXT,
                    elinewidth=0.7, capsize=1.5)
    ax.set_xticks(x)
    ax.set_xticklabels(groups)
    ax.set_title(METRIC_TITLE.get(metric, metric), loc="left")
    ax.grid(axis="x", visible=False)


def fig_main(exp_dir, summary, raw, methods):
    cols = colors_for(methods)
    sizes = sorted(summary["scenario_size"].unique(), key=size_key)
    ms = [m for m in ("J", "slot_fill", "unserved_critical", "dist_mean") if m in set(summary["metric"])]
    fig, axes = plt.subplots(2, 2, figsize=(7.0, 4.6))
    for ax, metric in zip(axes.flat, ms):
        grouped_bars(ax, summary, metric, sizes, "scenario_size", methods, cols)
        ax.set_xlabel("Units x incidents")
    axes.flat[0].legend(ncol=4, loc="upper left", bbox_to_anchor=(0, 1.42), frameon=False)
    fig.tight_layout()
    save(fig, exp_dir / "figures", "fig_main_bars.pdf")

    fig, axes = plt.subplots(1, len(sizes), figsize=(1.9 * len(sizes) + 0.5, 2.4), squeeze=False)
    for ax, size in zip(axes[0], sizes):
        for k, m in enumerate(methods):
            d = get(summary, "dist_mean", m, scenario_size=size)
            j = get(summary, "J", m, scenario_size=size)
            if d.empty or j.empty:
                continue
            d, j = d.iloc[0], j.iloc[0]
            ax.errorbar(d["mean"], j["mean"], xerr=[[d["mean"] - d["ci_lo"]], [d["ci_hi"] - d["mean"]]],
                        yerr=[[j["mean"] - j["ci_lo"]], [j["ci_hi"] - j["mean"]]], fmt=MARKERS[k % len(MARKERS)],
                        color=cols[m], ms=5, elinewidth=0.7, mec="white", mew=0.6, label=label(m))
            ax.annotate(label(m), (d["mean"], j["mean"]), xytext=(3, 3), textcoords="offset points", fontsize=5.5, color=TEXT2)
        ax.set_title(size, loc="left")
        ax.set_xlabel("Mean distance (km)")
    axes[0][0].set_ylabel("J")
    fig.tight_layout()
    save(fig, exp_dir / "figures", "fig_dist_vs_J.pdf")


def paired_delta(raw, ref, other, metric, by=None):
    s = raw[raw["metric"] == metric]
    w = s.pivot_table(index=["scenario_size", "sweep", "seed"], columns="method", values="value", aggfunc="mean")
    if ref not in w or other not in w:
        return np.nan, np.nan, np.nan
    d = (w[other] - w[ref]).dropna().to_numpy()
    if d.size == 0:
        return np.nan, np.nan, np.nan
    lo, hi = stats.bootstrap_ci(d)
    return float(d.mean()), lo, hi


def fig_ablation(exp_dir, summary, raw, methods):
    others = [m for m in methods if m != "resqnet"]
    ms = [m for m in ("J", "slot_fill", "unserved_critical", "dist_mean") if m in set(raw["metric"])]
    fig, axes = plt.subplots(1, len(ms), figsize=(1.9 * len(ms) + 1.2, 0.32 * len(others) + 1.0), sharey=True, squeeze=False)
    y = np.arange(len(others))
    for ax, metric in zip(axes[0], ms):
        vals = [paired_delta(raw, "resqnet", o, metric) for o in others]
        mean = np.array([v[0] for v in vals])
        lo = np.array([v[1] for v in vals])
        hi = np.array([v[2] for v in vals])
        ax.barh(y, mean, 0.6, color=SLOTS[0], edgecolor="white")
        ax.errorbar(mean, y, xerr=[mean - lo, hi - mean], fmt="none", ecolor=TEXT, elinewidth=0.7, capsize=1.5)
        ax.axvline(0, color=TEXT2, lw=0.8)
        ax.set_title(f"Δ {METRIC_TITLE.get(metric, metric).split(' (')[0]}", loc="left")
        ax.grid(axis="y", visible=False)
    axes[0][0].set_yticks(y)
    axes[0][0].set_yticklabels([label(o) for o in others])
    axes[0][0].invert_yaxis()
    fig.suptitle("Variant minus ResQNet (paired by seed, 95 % bootstrap CI)", x=0.01, ha="left", fontsize=8, color=TEXT2)
    fig.tight_layout()
    save(fig, exp_dir / "figures", "fig_ablation_deltas.pdf")


def line_panel(ax, summary, metric, xkey, methods, cols, style_key=None, styles=None, xlog=False):
    """Lines of mean with CI band vs the sweep value `xkey`; optional line style per value of `style_key`."""
    summary = summary.assign(_x=summary["sweep"].map(lambda s: parse_sweep(s).get(xkey)),
                             _style=summary["sweep"].map(lambda s: parse_sweep(s).get(style_key) if style_key else None))
    for k, m in enumerate(methods):
        for style_val, ls in (styles or {None: "-"}).items():
            s = get(summary, metric, m)
            if style_key is not None:
                s = s[s["_style"] == style_val]
            s = s.dropna(subset=["_x"]).assign(_xf=lambda d: d["_x"].astype(float)).sort_values("_xf")
            if s.empty:
                continue
            ax.plot(s["_xf"], s["mean"], ls=ls, color=cols[m], marker=MARKERS[k % len(MARKERS)], ms=3.5,
                    label=label(m) if ls == "-" else None)
            ax.fill_between(s["_xf"], s["ci_lo"], s["ci_hi"], color=cols[m], alpha=0.12, lw=0)
    ax.set_title(METRIC_TITLE.get(metric, metric), loc="left")
    if xlog:
        ax.set_xscale("log")


def fig_lambda(exp_dir, summary, raw, methods):
    cols = colors_for(methods)
    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.6))
    for ax, metric in zip(axes, ("J", "E")):
        line_panel(ax, summary, metric, "lambda", methods, cols)
        ax.set_xlabel("λ (per minute)")
    axes[0].legend(frameon=False, ncol=1, loc="best")
    fig.tight_layout()
    save(fig, exp_dir / "figures", "fig_lambda.pdf")


def fig_closures(exp_dir, summary, raw, methods):
    cols = colors_for(methods)
    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.8))
    for ax, metric in zip(axes, ("J", "dist_mean")):
        line_panel(ax, summary, metric, "closure_fraction", methods, cols, style_key="closure_info",
                   styles={"informed": "-", "stale": "--"})
        ax.set_xlabel("Fraction of directed road edges closed")
    axes[0].legend(frameon=False, loc="best", title="solid: informed map, dashed: stale map", title_fontsize=6)
    fig.tight_layout()
    save(fig, exp_dir / "figures", "fig_closures.pdf")


def fig_weights(exp_dir, summary, raw, methods):
    s = summary.assign(**{k: summary["sweep"].map(lambda v, i=i: float(parse_sweep(v)["w"].split(",")[i]))
                          for i, k in enumerate(("wd", "wr", "ws"))})

    def tri(df):  # barycentric -> 2D (W_DIST right, W_ROLE top)
        return df["wd"] + 0.5 * df["wr"], df["wr"] * np.sqrt(3) / 2

    fig, axes = plt.subplots(1, 2, figsize=(7.0, 3.0))
    r = get(s, "J", "resqnet")
    if not r.empty:
        x, y = tri(r)
        sc = axes[0].scatter(x, y, c=r["mean"], cmap=SEQ, s=60, marker="h", edgecolors="white", linewidths=0.6)
        fig.colorbar(sc, ax=axes[0], label="mean J (ResQNet)", shrink=0.8)
        axes[0].set_title("ResQNet J over dispatch weights", loc="left")
    t = get(s, "J", "teacher_hungarian")
    if not r.empty and not t.empty:
        m = r.merge(t, on="sweep", suffixes=("", "_t"))
        x, y = tri(m)
        diff = m["mean"] - m["mean_t"]
        lim = float(np.nanmax(np.abs(diff))) or 1e-9
        sc = axes[1].scatter(x, y, c=diff, cmap=DIV, vmin=-lim, vmax=lim, s=60, marker="h", edgecolors="white", linewidths=0.6)
        fig.colorbar(sc, ax=axes[1], label="mean J: ResQNet − Hungarian (score)", shrink=0.8)
        axes[1].set_title("Difference to one-to-one Hungarian", loc="left")
    for ax in axes:
        ax.plot([0, 1, 0.5, 0], [0, 0, np.sqrt(3) / 2, 0], color=TEXT2, lw=0.6)
        ax.text(1.0, -0.06, "W_DIST = 1", ha="center", fontsize=6, color=TEXT2)
        ax.text(0.5, np.sqrt(3) / 2 + 0.03, "W_ROLE = 1", ha="center", fontsize=6, color=TEXT2)
        ax.text(0.0, -0.06, "W_SEV = 1", ha="center", fontsize=6, color=TEXT2)
        pre =(0.5 + 0.5 * 0.3, 0.3 * np.sqrt(3) / 2)
        ax.annotate("pre-registered (0.5, 0.3, 0.2)", pre, xytext=(8, 14), textcoords="offset points", fontsize=5.5,
                    color=TEXT2, arrowprops={"arrowstyle": "-", "color": TEXT2, "lw": 0.5})
        ax.set_aspect("equal")
        ax.axis("off")
    fig.tight_layout()
    save(fig, exp_dir / "figures", "fig_weights.pdf")


def fig_surge(exp_dir, summary, raw, methods):
    cols = colors_for(methods)
    s = summary.assign(group=summary["sweep"].map(lambda v: "surge" if parse_sweep(v).get("surge") == "true" else "uniform"))
    ms = [m for m in ("J", "slot_fill", "unserved_critical", "dist_mean") if m in set(s["metric"])]
    fig, axes = plt.subplots(1, len(ms), figsize=(1.8 * len(ms) + 0.6, 2.6), squeeze=False)
    for ax, metric in zip(axes[0], ms):
        grouped_bars(ax, s, metric, ["uniform", "surge"], "group", methods, cols)
    axes[0][0].legend(ncol=len(methods), loc="upper left", bbox_to_anchor=(0, 1.32), frameon=False)
    fig.tight_layout()
    save(fig, exp_dir / "figures", "fig_surge.pdf")


def fig_scaling(exp_dir, summary, raw, methods):
    cols = colors_for(methods)
    r = raw[raw["metric"] == "runtime_ms"].copy()
    r["U"] = r["scenario_size"].map(lambda s: size_key(s)[0])
    fig, ax = plt.subplots(figsize=(4.2, 3.0))
    for k, m in enumerate(methods):
        g = r[r["method"] == m].groupby("U")["value"]
        if g.ngroups == 0:
            continue
        med, q1, q3 = g.median(), g.quantile(0.25), g.quantile(0.75)
        ax.plot(med.index, med.values, color=cols[m], marker=MARKERS[k % len(MARKERS)], ms=3.5, label=label(m))
        ax.fill_between(med.index, q1.values, q3.values, color=cols[m], alpha=0.12, lw=0)
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("Units = incidents")
    ax.set_ylabel("Runtime per instance (ms, median, IQR)")
    ax.legend(frameon=False, fontsize=6, loc="upper left")
    fig.tight_layout()
    save(fig, exp_dir / "figures", "fig_scaling.pdf")


def fig_opt_gap(exp_dir, summary, raw, methods):
    ms = [m for m in ("opt_gap_pct", "opt_gap_syn_pct") if m in set(raw["metric"])]
    if not ms:
        return
    others = [m for m in methods if not m.startswith("exact_mip")]
    cols = colors_for(methods)
    fig, axes = plt.subplots(1, len(ms), figsize=(3.6 * len(ms), 2.8), squeeze=False)
    for ax, metric in zip(axes[0], ms):
        data = [raw[(raw["metric"] == metric) & (raw["method"] == m)]["value"].to_numpy() for m in others]
        keep = [k for k, d in enumerate(data) if d.size]
        if not keep:
            continue
        bp =ax.boxplot([data[k] for k in keep], vert=False, widths=0.6, patch_artist=True, showfliers=True,
                        flierprops={"marker": ".", "ms": 2, "mec": TEXT2}, medianprops={"color": TEXT, "lw": 1})
        for patch, k in zip(bp["boxes"], keep):
            patch.set_facecolor(cols[others[k]])
            patch.set_edgecolor("white")
        ax.set_yticks(range(1, len(keep) + 1))
        ax.set_yticklabels([label(others[k]) for k in keep])
        ax.invert_yaxis()
        ax.set_title(METRIC_TITLE[metric], loc="left")
        ax.set_xlabel("100 (OPT − value) / OPT")
        ax.grid(axis="y", visible=False)
    fig.tight_layout()
    save(fig, exp_dir / "figures", "fig_opt_gap.pdf")


def fig_neural(exp_dir, summary, raw, methods):
    cols = colors_for(methods)
    s = summary.assign(group="all")
    neural = [m for m in methods if "neural" in m]
    fig, axes = plt.subplots(1, 3, figsize=(7.4, 2.6))
    for ax, metric in zip(axes[:2], ("J", "slot_objective")):
        grouped_bars(ax, s, metric, ["all"], "group", methods, cols)
        ax.set_xticks([])
    axes[0].legend(ncol=3, loc="upper left", bbox_to_anchor=(0, 1.38), frameon=False)
    ax = axes[2]
    w = raw[raw["metric"] == "J"].pivot_table(index="seed", columns="method", values="value", aggfunc="mean")
    lo, hi = np.inf, -np.inf
    for k, m in enumerate(neural):
        if m in w and "resqnet" in w:
            p = w[["resqnet", m]].dropna()
            ax.scatter(p["resqnet"], p[m], s=8, color=cols[m], marker=MARKERS[k % len(MARKERS)], label=label(m),
                       edgecolors="white", linewidths=0.3)
            lo, hi = min(lo, p.min().min()), max(hi, p.max().max())
    if np.isfinite(lo):
        ax.plot([lo, hi], [lo, hi], color=TEXT2, lw=0.7, ls=":")
        ax.legend(frameon=False, fontsize=6)
    ax.set_xlabel("J, ResQNet (analytic teacher)")
    ax.set_ylabel("J, neural variant")
    ax.set_title("Per seed", loc="left")
    fig.tight_layout()
    save(fig, exp_dir / "figures", "fig_neural.pdf")


def fig_smoke(exp_dir, summary, raw, methods):
    """Smoke run: main-style figures on the first sweep point only (a pipeline check, not a result)."""
    first = sorted(summary["sweep"].unique())[0]
    fig_main(exp_dir, summary[summary["sweep"] == first], raw[raw["sweep"] == first], methods)
    fig_opt_gap(exp_dir, summary, raw, methods)


FIGURES = {"main": fig_main, "ablation": fig_ablation, "sensitivity_lambda": fig_lambda,
           "sensitivity_weights": fig_weights, "road_closures": fig_closures, "surge": fig_surge,
           "scaling": fig_scaling, "optimality_gap": fig_opt_gap, "neural": fig_neural, "smoke": fig_smoke}


def plot(exp_dir: Path):
    exp = exp_dir.name
    if exp not in FIGURES:
        print(f"[{exp}] no figure defined")
        return
    if not (exp_dir / "summary.csv").exists():
        sys.exit(f"{exp_dir / 'summary.csv'} missing; run experiments/analyze.py first")
    summary = pd.read_csv(exp_dir / "summary.csv", dtype={"scenario_size": str, "sweep": str}, keep_default_na=False,
                          na_values={c: ["nan", "NaN", ""] for c in ("mean", "std", "median", "ci_lo", "ci_hi")})
    raw = add_gap_rows(load_raw(exp_dir))
    methods = method_order(exp_dir, raw)
    print(f"[{exp}] plotting")
    FIGURES[exp](exp_dir, summary, raw, methods)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--experiment")
    g.add_argument("--all", action="store_true")
    ap.add_argument("--results-root", default=str(DEFAULT_ROOT))
    args = ap.parse_args(argv)
    root = Path(args.results_root)
    dirs = sorted(p.parent for p in root.glob("*/summary.csv")) if args.all else [root / args.experiment]
    for d in dirs:
        plot(d)


if __name__ == "__main__":
    main()
