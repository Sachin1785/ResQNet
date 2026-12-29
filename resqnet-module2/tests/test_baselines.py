"""Baselines of resqnet.eval.baselines. Torch-free except the resqnet_* tests (importorskip)."""
import json

import numpy as np
import pytest

from resqnet.eval import baselines as B
from resqnet.eval.metrics import compute_metrics, validate_assignment
from resqnet.eval.scenarios import make_suite_scenario, make_toy_scenario, required_slots

TORCH_FREE = ["greedy_nearest", "hungarian_distance", "teacher_hungarian", "round_robin", "greedy_delta_j"]
SIZES = [(20, 10), (10, 20), (15, 15)]


def one_to_one(a):
    return len({u for u, _ in a}) == len(a) and len({i for _, i in a}) == len(a)


@pytest.mark.parametrize("U,I", SIZES)
@pytest.mark.parametrize("method", ["round_robin", "hungarian_distance", "teacher_hungarian"])
def test_one_to_one_methods(method, U, I):
    scn = make_suite_scenario(1010, U, I)
    a, meta = B.run_method(method, scn)
    assert one_to_one(a)
    assert len(a) == min(U, I)
    assert meta["multi_unit"] is False
    assert compute_metrics(scn, a)["max_units_per_incident"] <= 1


def test_round_robin_follows_arrival_and_rotation():
    scn = make_suite_scenario(1011, 6, 4)
    a, _ = B.run_method("round_robin", scn)
    assert a == [(0, 0), (1, 1), (2, 2), (3, 3)]
    scn = make_suite_scenario(1011, 3, 5)
    a, _ = B.run_method("round_robin", scn)
    assert a == [(0, 0), (1, 1), (2, 2)]


def test_hungarian_distance_is_distance_optimal():
    scn = make_suite_scenario(1012, 6, 6)
    a, _ = B.run_method("hungarian_distance", scn)
    best = sum(scn.dist_km[u, i] for u, i in a)
    rng = np.random.default_rng(0)
    for _ in range(200):
        perm = rng.permutation(6)
        assert best <= sum(scn.dist_km[u, perm[u]] for u in range(6)) + 1e-9


@pytest.mark.parametrize("U,I", SIZES)
@pytest.mark.parametrize("method", TORCH_FREE)
def test_assignments_valid(method, U, I):
    scn = make_suite_scenario(1013, U, I)
    a, meta = B.run_method(method, scn)
    validate_assignment(a, U, I)
    assert "multi_unit" in meta


def test_greedy_nearest_respects_slots_and_agencies():
    scn = make_suite_scenario(1014, 40, 15)
    a, _ = B.run_method("greedy_nearest", scn)
    count = {}
    for u, i in a:
        ag = scn.units[u]["agency"]
        assert ag in required_slots(scn.incidents[i])
        count[(i, ag)] = count.get((i, ag), 0) + 1
    for (i, ag), n in count.items():
        assert n <= required_slots(scn.incidents[i])[ag]


def test_greedy_nearest_takes_nearest_in_severity_order():
    # one medical unit, two medical incidents: the critical one gets it even though it is farther
    scn = make_toy_scenario([2], [("medical", 1), ("medical", 5)], [[1.0, 9.0]])
    a, _ = B.run_method("greedy_nearest", scn)
    assert a == [(0, 1)]


def test_greedy_delta_j_matches_metric_j_and_is_not_degenerate():
    for seed, (U, I) in zip(range(1015, 1019), [(20, 10), (10, 20), (30, 12), (8, 8)]):
        scn = make_suite_scenario(seed, U, I)
        a, meta = B.run_method("greedy_delta_j", scn)
        m = compute_metrics(scn, a)
        assert len(a) > 0
        assert m["J"] > 0 and m["G"] < 1
        assert meta["greedy_J_internal"] == pytest.approx(m["J"], abs=1e-9)
        # no single remaining pair improves J (greedy stopping rule)
        used = {u for u, _ in a}
        for u in range(U):
            if u in used:
                continue
            for i in range(I):
                assert compute_metrics(scn, a + [(u, i)])["J"] <= m["J"] + 1e-9


@pytest.mark.parametrize("lam", [0.0, 0.0202, 0.1054])
def test_greedy_delta_j_uses_lambda(lam):
    scn = make_suite_scenario(1019, 20, 10)
    a, meta = B.run_method("greedy_delta_j", scn, {"lam": lam})
    assert meta["greedy_J_internal"] == pytest.approx(compute_metrics(scn, a, lam=lam)["J"], abs=1e-9)


def test_teacher_uses_weights():
    from scipy.optimize import linear_sum_assignment

    scn = make_suite_scenario(1020, 15, 10)
    a, _ = B.run_method("teacher_hungarian", scn, {"weights": [1.0, 0.0, 0.0]})
    S = 1.0 / (1.0 + scn.dist_km)
    r, c = linear_sum_assignment(-S)
    assert sum(S[u, i] for u, i in a) == pytest.approx(S[r, c].sum())


def test_unknown_method_and_params_rejected():
    scn = make_suite_scenario(1021, 5, 3)
    with pytest.raises(KeyError):
        B.run_method("nope", scn)
    with pytest.raises(KeyError):
        B.run_method("round_robin", scn, {"typo_param": 1})


# ------------------------------------------------------------------------------- resqnet (needs torch)

def _needs_solve_rounds():
    pytest.importorskip("torch")


@pytest.mark.parametrize("U,I", SIZES)
def test_resqnet_no_slots_is_one_to_one(U, I):
    _needs_solve_rounds()
    scn = make_suite_scenario(1022, U, I)
    a, meta = B.run_method("resqnet", scn, {"use_slots": False})
    validate_assignment(a, U, I)
    assert one_to_one(a)
    assert meta["multi_unit"] is False


@pytest.mark.parametrize("method", ["resqnet", "resqnet_mcfp"])
def test_resqnet_variants_valid(method):
    _needs_solve_rounds()
    scn = make_suite_scenario(1023, 30, 15, surge=True)
    a, meta = B.run_method(method, scn)
    validate_assignment(a, 30, 15)
    assert len(a) > 0
    assert meta["rounds_used"] <= 3
    a1, _ = B.run_method(method, scn, {"max_rounds": 1})
    assert compute_metrics(scn, a1)["max_units_per_incident"] <= 1  # one round = one unit per incident


def test_resqnet_neural_skipped_when_manifest_does_not_validate(tmp_path):
    _needs_solve_rounds()
    (tmp_path / "resqnet_scorer.pt").write_bytes(b"not a checkpoint")
    (tmp_path / "manifest.json").write_text(json.dumps({"validated": False, "domains": []}), encoding="utf-8")
    scn = make_suite_scenario(1024, 10, 5)
    with pytest.raises(B.MethodSkipped, match="does not validate"):
        B.run_method("resqnet_neural", scn, {"weights_dir": str(tmp_path)})


def test_resqnet_neural_skipped_when_weights_missing(tmp_path):
    _needs_solve_rounds()
    scn = make_suite_scenario(1025, 10, 5)
    with pytest.raises(B.MethodSkipped, match="missing"):
        B.run_method("resqnet_neural", scn, {"weights_dir": str(tmp_path)})
