"""Precision-oriented calibration for ResQNetMatcher (plan R-2.2).

1. fit a temperature T on VALIDATION logits (minimise NLL), report ECE before/after
2. pick the operating threshold on the VALIDATION PR curve:
     tau_hi = smallest threshold with precision >= target and recall >= recall_min
              (falls back to the F-beta optimum, beta=0.5, if the target is unreachable)
     tau_lo = largest threshold with "mismatch" precision >= target (NPV), i.e. confident rejects
   scores between tau_lo and tau_hi -> "abstain" (Gemini, then a human)
3. freeze {T, tau_lo, tau_hi} in thresholds.json (versioned). Test metrics are reported ONLY at
   these frozen values.

Pure numpy, so it runs anywhere:
    python -m ml.matcher.calibrate --val val_logits.npz --test test_logits.npz --out ml/matcher/thresholds.json
(npz files hold arrays `logits` and `labels`, produced by ml.matcher.eval --dump-logits).
"""
import argparse
import itertools
import json
from datetime import UTC, datetime

import numpy as np


def sigmoid(x):
    return 1.0 / (1.0 + np.exp(-x))


def nll(logits, labels, T):
    p = np.clip(sigmoid(logits / T), 1e-7, 1 - 1e-7)
    return float(-np.mean(labels * np.log(p) + (1 - labels) * np.log(1 - p)))


def fit_temperature(logits, labels, lo=0.05, hi=20.0, iters=80):
    """Golden-section search on log T (NLL is unimodal in T for a fixed set of logits)."""
    a, b = np.log(lo), np.log(hi)
    g = (np.sqrt(5) - 1) / 2
    c, d = b - g * (b - a), a + g * (b - a)
    for _ in range(iters):
        if nll(logits, labels, np.exp(c)) < nll(logits, labels, np.exp(d)):
            b = d
        else:
            a = c
        c, d = b - g * (b - a), a + g * (b - a)
    return float(np.exp((a + b) / 2))


def ece(probs, labels, bins=15):
    edges = np.linspace(0, 1, bins + 1)
    total = 0.0
    for lo, hi in itertools.pairwise(edges):
        m = (probs > lo) & (probs <= hi) if lo > 0 else (probs >= lo) & (probs <= hi)
        if m.any():
            total += m.mean() * abs(probs[m].mean() - labels[m].mean())
    return float(total)


def confusion(probs, labels, tau):
    pred = probs >= tau
    tp = int(np.sum(pred & (labels == 1)))
    fp = int(np.sum(pred & (labels == 0)))
    fn = int(np.sum(~pred & (labels == 1)))
    tn = int(np.sum(~pred & (labels == 0)))
    return tp, fp, fn, tn


def pr_at(probs, labels, tau):
    tp, fp, fn, _ = confusion(probs, labels, tau)
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return precision, recall


def choose_thresholds(probs, labels, precision_target=0.85, recall_min=0.5, beta=0.5):
    cands = np.unique(np.round(probs, 4))
    best_hi, best_fb = None, (-1.0, 0.5)
    for t in cands:
        p, r = pr_at(probs, labels, t)
        if p >= precision_target and r >= recall_min and best_hi is None:
            best_hi = float(t)
        fb = (1 + beta**2) * p * r / (beta**2 * p + r) if p + r else 0.0
        if fb > best_fb[0]:
            best_fb = (fb, float(t))
    target_met = best_hi is not None
    tau_hi = best_hi if target_met else best_fb[1]
    # tau_lo: largest threshold where predicting "mismatch" below it is >= precision_target correct
    tau_lo = 0.0
    for t in sorted(cands):
        below = probs < t
        if below.sum() == 0:
            continue
        npv = float(np.mean(labels[below] == 0))
        if npv >= precision_target and t <= tau_hi:
            tau_lo = float(t)
    return {"tau_hi": tau_hi, "tau_lo": min(tau_lo, tau_hi), "precision_target_met_on_val": target_met}


def three_way_report(probs, labels, tau_lo, tau_hi):
    match = probs >= tau_hi
    mismatch = probs <= tau_lo
    abstain = ~(match | mismatch)
    return {
        "match_precision": float(np.mean(labels[match] == 1)) if match.any() else None,
        "match_recall": float(np.sum(match & (labels == 1)) / max(1, np.sum(labels == 1))),
        "mismatch_precision": float(np.mean(labels[mismatch] == 0)) if mismatch.any() else None,
        "abstain_rate": float(abstain.mean()),
        "coverage": float(1 - abstain.mean()),
    }


def auprc(probs, labels):
    order = np.argsort(-probs)
    y = labels[order]
    tp = np.cumsum(y)
    precision = tp / np.arange(1, len(y) + 1)
    return float(np.sum(precision * y) / max(1, y.sum()))


def bootstrap_ci(probs, labels, fn, n=1000, seed=0):
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(n):
        idx = rng.integers(0, len(labels), len(labels))
        v = fn(probs[idx], labels[idx])
        if v is not None:
            vals.append(v)
    return [float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))]


def calibrate(val_logits, val_labels, test_logits=None, test_labels=None, precision_target=0.85, recall_min=0.5,
              version=None):
    T = fit_temperature(val_logits, val_labels)
    raw_val, cal_val = sigmoid(val_logits), sigmoid(val_logits / T)
    th = choose_thresholds(cal_val, val_labels, precision_target, recall_min)
    out = {
        "version": version or datetime.now(UTC).strftime("cal-%Y%m%dT%H%M%SZ"),
        "temperature": T,
        **th,
        "precision_target": precision_target,
        "recall_min": recall_min,
        "val": {"ece_before": ece(raw_val, val_labels), "ece_after": ece(cal_val, val_labels),
                "auprc": auprc(cal_val, val_labels), **three_way_report(cal_val, val_labels, th["tau_lo"], th["tau_hi"])},
    }
    if test_logits is not None:
        cal_test = sigmoid(test_logits / T)
        tp, fp, fn, tn = confusion(cal_test, test_labels, th["tau_hi"])
        out["test_at_frozen_thresholds"] = {
            "confusion_matrix [[tn, fp], [fn, tp]]": [[tn, fp], [fn, tp]],
            "precision": tp / (tp + fp) if tp + fp else None,
            "recall": tp / (tp + fn) if tp + fn else None,
            "auprc": auprc(cal_test, test_labels),
            "auprc_95ci": bootstrap_ci(cal_test, test_labels, auprc),
            "ece": ece(cal_test, test_labels),
            **three_way_report(cal_test, test_labels, th["tau_lo"], th["tau_hi"]),
        }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--val", required=True)
    ap.add_argument("--test")
    ap.add_argument("--out", default="ml/matcher/thresholds.json")
    ap.add_argument("--precision", type=float, default=0.85)
    ap.add_argument("--recall-min", type=float, default=0.5)
    ap.add_argument("--version")
    a = ap.parse_args()
    v = np.load(a.val)
    t = np.load(a.test) if a.test else None
    res = calibrate(v["logits"], v["labels"], t["logits"] if t is not None else None, t["labels"] if t is not None else None,
                    a.precision, a.recall_min, a.version)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=2)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
