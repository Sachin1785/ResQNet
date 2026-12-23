"""Evaluate a matcher checkpoint on a saved split at the FROZEN thresholds, with error slices.

    uv run --extra torch python -m ml.matcher.eval --ckpt checkpoints/matcher.pt \
        --records data/disastervqa_claims.jsonl --split test --thresholds ml/matcher/thresholds.json

Also usable on already-dumped logits (no torch needed):
    python -m ml.matcher.eval --logits test_logits.npz --pairs-jsonl test_pairs.jsonl

Writes ml/matcher/reports/error_analysis.md: error rates by negative type, disaster type and claim
length, so the top failure modes are visible (R-2.3).
"""
import argparse
import json
import os
from collections import defaultdict

import numpy as np

from ml.matcher.calibrate import auprc, ece, sigmoid, three_way_report


def slice_errors(pairs, probs, tau):
    groups = defaultdict(lambda: [0, 0])  # key -> [errors, total]
    for p, prob in zip(pairs, probs, strict=False):
        pred = int(prob >= tau)
        wrong = int(pred != p["label"])
        n_words = len(p["claim"].split())
        for key in (f"neg_type={p.get('neg_type', '?')}", f"disaster={p.get('disaster_type', '?')}",
                    f"claim_len={'short(<=5)' if n_words <= 5 else 'medium(6-12)' if n_words <= 12 else 'long(>12)'}"):
            groups[key][0] += wrong
            groups[key][1] += 1
    return {k: {"error_rate": round(e / t, 3), "n": t} for k, (e, t) in sorted(groups.items())}


def report(pairs, logits, thresholds, out_md=None):
    labels = np.array([p["label"] for p in pairs])
    probs = sigmoid(np.asarray(logits) / thresholds.get("temperature", 1.0))
    res = {
        "n": len(pairs),
        "auprc": auprc(probs, labels),
        "ece": ece(probs, labels),
        "threshold_version": thresholds.get("version"),
        **three_way_report(probs, labels, thresholds["tau_lo"], thresholds["tau_hi"]),
        "slices": slice_errors(pairs, probs, thresholds["tau_hi"]),
    }
    if out_md:
        worst = sorted(((k, v) for k, v in res["slices"].items() if v["n"] >= 10), key=lambda kv: -kv[1]["error_rate"])[:6]
        lines = ["# Matcher error analysis", "", f"Thresholds: {res['threshold_version']}", "",
                 (f"AUPRC {res['auprc']:.3f}, ECE {res['ece']:.3f}, match precision {res['match_precision']}, "
                 f"abstain rate {res['abstain_rate']:.2f}"), "", "| Slice | Error rate | n |", "|---|---|---|"]
        lines += [f"| {k} | {v['error_rate']} | {v['n']} |" for k, v in worst]
        lines += ["", "Top failure modes -> actions are filled in after reviewing misclassified examples."]
        os.makedirs(os.path.dirname(out_md), exist_ok=True)
        open(out_md, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--thresholds", default="ml/matcher/thresholds.json")
    ap.add_argument("--logits")
    ap.add_argument("--pairs-jsonl")
    ap.add_argument("--report-md", default="ml/matcher/reports/error_analysis.md")
    a = ap.parse_args()
    th = json.load(open(a.thresholds, encoding="utf-8"))
    pairs = [json.loads(line) for line in open(a.pairs_jsonl, encoding="utf-8")]
    logits = np.load(a.logits)["logits"]
    print(json.dumps(report(pairs, logits, th, a.report_md), indent=2))


if __name__ == "__main__":
    main()
