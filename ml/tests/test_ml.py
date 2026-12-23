import json

import numpy as np
import pytest

from ml.classify.classifier import (
    CLASSES,
    CoralSeverity,
    LinearProbe,
    ZeroShotClassifier,
    coral_targets,
    macro_f1,
    text_severity_features,
)
from ml.ird.baseline import build_dataset, evaluate, split_by_source, train
from ml.ird.features import FEATURE_NAMES, spectrum_features
from ml.ird.synth import procedural_scene, recapture
from ml.matcher import data as D
from ml.matcher.calibrate import calibrate, choose_thresholds, ece, fit_temperature, sigmoid
from ml.matcher.eval import report

# ---------------------------------------------------------------- matcher data


def records(n=60):
    types = ["fire", "flood", "earthquake", "storm"]
    claims = {
        "fire": ["a fire is burning in the building", "smoke visible", "firefighters spray water on flames"],
        "flood": ["the street is flooded with water", "damage present", "people wade through the flood"],
        "earthquake": ["the house collapsed after the earthquake", "debris", "rescuers search the rubble"],
        "storm": ["the storm tore off the roof", "emergency vehicles", "trees fell during the hurricane"],
    }
    return [{"image_id": f"img{i}", "image_path": f"/x/{i}.jpg", "disaster_type": types[i % 4], "claims": claims[types[i % 4]]}
            for i in range(n)]


def test_generic_claims_are_filtered():
    assert D.is_generic("smoke visible") and D.is_generic("damage present") and D.is_generic("debris")
    assert not D.is_generic("a fire is burning in the building")


def test_pairs_have_positives_and_both_negative_types():
    pairs = D.make_claim_pairs(records())
    kinds = {p["neg_type"] for p in pairs}
    assert kinds == {"pos", "contradiction", "cross_image"}
    assert all(not D.is_generic(p["claim"]) for p in pairs)
    contra = [p for p in pairs if p["neg_type"] == "contradiction"]
    assert all(p["label"] == 0 for p in contra)
    # cross-image negatives come from a different disaster type
    for p in pairs:
        if p["neg_type"] == "cross_image":
            assert p["claim"] not in [c for r in records() if r["image_id"] == p["image_id"] for c in r["claims"]]


def test_split_is_deterministic_disjoint_and_exportable(tmp_path):
    ids = [r["image_id"] for r in records(100)]
    s1, s2 = D.split_image_ids(ids), D.split_image_ids(list(reversed(ids)))
    assert s1 == s2
    assert [len(s1[k]) for k in ("train", "val", "test")] == [70, 15, 15]
    h = D.export_split_manifests(s1, tmp_path)
    assert D.load_split_manifests(tmp_path) == s1 and len(h) == 64
    with pytest.raises(AssertionError):
        D.assert_disjoint({"train": ["a"], "test": ["a"]})


# ---------------------------------------------------------------- calibration


def overconfident(n=4000, seed=0):
    rng = np.random.default_rng(seed)
    y = rng.integers(0, 2, n)
    true_logit = np.where(y == 1, 1.0, -1.0) + rng.normal(0, 1.2, n)
    return true_logit * 4.0, y  # 4x too confident


def test_temperature_scaling_reduces_ece():
    lg, y = overconfident()
    T = fit_temperature(lg, y)
    assert 2.5 < T < 6.0
    assert ece(sigmoid(lg / T), y) < ece(sigmoid(lg), y) / 2


def test_thresholds_meet_precision_target_on_val_and_three_way():
    lg, y = overconfident()
    th = choose_thresholds(sigmoid(lg / fit_temperature(lg, y)), y, precision_target=0.85, recall_min=0.5)
    assert th["precision_target_met_on_val"] and th["tau_lo"] <= th["tau_hi"]
    vl, vy = overconfident(seed=1)
    tl, ty = overconfident(seed=2)
    res = calibrate(vl, vy, tl, ty)
    t = res["test_at_frozen_thresholds"]
    assert t["match_precision"] >= 0.8 and 0 < t["abstain_rate"] < 1
    assert res["val"]["ece_after"] < res["val"]["ece_before"]


def test_unreachable_target_falls_back_to_f_half():
    rng = np.random.default_rng(0)
    y = rng.integers(0, 2, 500)
    th = choose_thresholds(rng.random(500), y, precision_target=0.99, recall_min=0.9)
    assert th["precision_target_met_on_val"] is False


def test_eval_report_slices(tmp_path):
    pairs = D.make_claim_pairs(records())
    rng = np.random.default_rng(0)
    logits = np.array([2.0 if p["label"] else -2.0 for p in pairs]) + rng.normal(0, 1.5, len(pairs))
    th = {"temperature": 1.0, "tau_lo": 0.3, "tau_hi": 0.7, "version": "t"}
    res = report(pairs, logits, th, str(tmp_path / "ea.md"))
    assert any(k.startswith("neg_type=contradiction") for k in res["slices"])
    assert (tmp_path / "ea.md").read_text().startswith("# Matcher error analysis")


# ---------------------------------------------------------------- IRD


def test_recapture_adds_high_frequency_peaks():
    rng = np.random.default_rng(0)
    clean = procedural_scene(rng)
    rec = recapture(clean, rng)
    assert rec.size == clean.size
    f_clean, f_rec = spectrum_features(clean), spectrum_features(rec)
    assert len(f_clean) == len(FEATURE_NAMES)
    peak = FEATURE_NAMES.index("peak_mid")
    assert f_rec[peak] > f_clean[peak]


def test_svm_baseline_separates_synthetic_recaptures_with_source_split():
    rng = np.random.default_rng(1)
    sources = [(f"s{i}", procedural_scene(rng, (192, 192))) for i in range(70)]
    X, y, g = build_dataset(sources, rng)
    tr, te = split_by_source(g)
    res = evaluate(train(X[tr], y[tr]), X[te], y[te])
    assert res["auc"] > 0.9  # synthetic-only; the real-recapture AUC is the number that matters


def test_ird_runtime_loads_svm(tmp_path):
    import joblib

    from ml.ird.inference import IRDRuntime

    rng = np.random.default_rng(2)
    sources = [(f"s{i}", procedural_scene(rng, (160, 160))) for i in range(30)]
    X, y, _ = build_dataset(sources, rng)
    joblib.dump({"model": train(X, y), "kind": "svm-fft"}, tmp_path / "svm.joblib")
    rt = IRDRuntime.load(str(tmp_path / "svm.joblib"))
    p_clean, p_rec = tmp_path / "c.jpg", tmp_path / "r.jpg"
    clean = procedural_scene(rng, (160, 160))
    clean.save(p_clean)
    recapture(clean, rng).save(p_rec)
    assert rt.score(str(p_rec)) > rt.score(str(p_clean))


# ---------------------------------------------------------------- classification


def fake_encoders(dim=32, seed=0):
    rng = np.random.default_rng(seed)
    centers = {c: rng.normal(size=dim) for c in CLASSES}

    def embed_text(t):
        for c in CLASSES:
            if any(w in t for w in {"fire": ["fire", "flames"], "flood": ["flood"], "collapse": ["collapse"],
                                     "accident": ["accident", "crash"], "medical": ["injured", "paramedic"],
                                     "other": ["normal", "everyday"]}[c]):
                return centers[c] + rng.normal(0, 0.1, dim)
        return rng.normal(size=dim)

    def embed_image(label):
        return centers[label] + rng.normal(0, 0.5, dim)

    return embed_image, embed_text


def test_zero_shot_and_linear_probe():
    embed_image, embed_text = fake_encoders()
    zs = ZeroShotClassifier(embed_text, temperature=0.1)
    labels = [CLASSES[i % len(CLASSES)] for i in range(120)]
    X = np.stack([embed_image(lab) for lab in labels])
    preds = [zs.predict(x) for x in X]
    assert macro_f1(labels, preds) > 0.8
    probe = LinearProbe().fit(X[:80], labels[:80])
    assert macro_f1(labels[80:], list(probe.predict(X[80:]))) > 0.8


def test_coral_is_rank_consistent_and_learns_order():
    assert coral_targets([0, 2, 3]).tolist() == [[0, 0, 0], [1, 1, 0], [1, 1, 1]]
    rng = np.random.default_rng(0)
    levels = rng.integers(0, 4, 400)
    X = np.stack([levels + rng.normal(0, 0.4, 400), rng.normal(size=400)], axis=1)
    m = CoralSeverity().fit(X[:300], levels[:300])
    acc = np.mean(m.predict_level(X[300:]) == levels[300:])
    assert acc > 0.7
    assert list(m.b) == sorted(m.b, reverse=True)
    assert m.suggest(X[:1])[0] in ("low", "medium", "high", "critical")
    f = text_severity_features("two people trapped and unconscious", report_count=3)
    assert f[0] == 1.0 and f.shape == (5,)


def test_thresholds_json_is_valid():
    th = json.load(open("matcher/thresholds.json", encoding="utf-8"))
    assert {"version", "temperature", "tau_lo", "tau_hi"} <= set(th) and th["tau_lo"] <= th["tau_hi"]
