"""IRD baseline: FFT features + RBF SVM, trained on synthetic recaptures.

    # from a folder of your own clean photos (recommended: ~300, varied scenes/devices)
    python -m ml.ird.baseline --clean-dir data/ird/clean --out ml/ird/checkpoints/svm.joblib
    # evaluate on REAL recaptures (photos of screens) + their clean originals
    python -m ml.ird.baseline --eval-real data/ird/real_test --model ml/ird/checkpoints/svm.joblib
    # smoke run with procedural scenes (no photos needed; synthetic-only numbers)
    python -m ml.ird.baseline --procedural 300 --out /tmp/svm.joblib

Splits are by source photo: a clean photo and all its synthetic recaptures land in the same split.
"""
import argparse
import glob
import json
import os

import joblib
import numpy as np
from PIL import Image
from sklearn.metrics import roc_auc_score, roc_curve
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

from ml.ird.features import FEATURE_NAMES, spectrum_features
from ml.ird.synth import procedural_scene, recapture


def build_dataset(sources, rng, recaptures_per_source=1):
    """sources: list of (source_id, PIL image). Returns X, y, groups."""
    X, y, groups = [], [], []
    for sid, img in sources:
        X.append(spectrum_features(img))
        y.append(0)
        groups.append(sid)
        for _ in range(recaptures_per_source):
            X.append(spectrum_features(recapture(img, rng)))
            y.append(1)
            groups.append(sid)
    return np.array(X), np.array(y), np.array(groups)


def split_by_source(groups, seed=42, test_frac=0.2):
    ids = np.unique(groups)
    rng = np.random.default_rng(seed)
    rng.shuffle(ids)
    test_ids = set(ids[: max(1, int(len(ids) * test_frac))])
    test = np.array([g in test_ids for g in groups])
    assert not (set(groups[test]) & set(groups[~test])), "source photo leaked across splits"
    return ~test, test


def tpr_at_fpr(y, scores, fpr_target=0.01):
    fpr, tpr, _ = roc_curve(y, scores)
    return float(np.interp(fpr_target, fpr, tpr))


def train(X, y):
    model = make_pipeline(StandardScaler(), SVC(kernel="rbf", C=4.0, gamma="scale", probability=True, class_weight="balanced"))
    model.fit(X, y)
    return model


def evaluate(model, X, y):
    s = model.predict_proba(X)[:, 1]
    return {"auc": float(roc_auc_score(y, s)), "tpr_at_1pct_fpr": tpr_at_fpr(y, s), "n": len(y)}


def load_sources(clean_dir):
    paths = sorted(glob.glob(os.path.join(clean_dir, "*.jpg")) + glob.glob(os.path.join(clean_dir, "*.png")))
    return [(os.path.basename(p), Image.open(p).convert("RGB")) for p in paths]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--clean-dir")
    ap.add_argument("--procedural", type=int, default=0)
    ap.add_argument("--eval-real", help="dir with clean/ and recaptured/ subfolders (real photos of screens)")
    ap.add_argument("--model")
    ap.add_argument("--out", default="ml/ird/checkpoints/svm.joblib")
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    if a.eval_real:
        model = joblib.load(a.model)
        clean = [spectrum_features(Image.open(p)) for p in sorted(glob.glob(os.path.join(a.eval_real, "clean", "*")))]
        recap = [spectrum_features(Image.open(p)) for p in sorted(glob.glob(os.path.join(a.eval_real, "recaptured", "*")))]
        X = np.array(clean + recap)
        y = np.array([0] * len(clean) + [1] * len(recap))
        print(json.dumps({"real_test": evaluate(model, X, y)}, indent=2))
        return
    if a.procedural:
        sources = [(f"proc-{i}", procedural_scene(rng)) for i in range(a.procedural)]
    else:
        sources = load_sources(a.clean_dir)
    X, y, g = build_dataset(sources, rng)
    tr, te = split_by_source(g, a.seed)
    model = train(X[tr], y[tr])
    res = {"synthetic_holdout": evaluate(model, X[te], y[te]), "features": FEATURE_NAMES,
           "note": "synthetic-only; report the real-recapture AUC from --eval-real before any claim"}
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    joblib.dump({"model": model, "kind": "svm-fft", "metrics": res}, a.out)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
