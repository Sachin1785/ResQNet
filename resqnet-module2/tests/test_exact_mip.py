"""Exact slot-capacity MIP (resqnet.eval.exact_mip). Torch-free except the resqnet comparison."""
import itertools

import numpy as np
import pytest

from resqnet.eval import baselines as B
from resqnet.eval.exact_mip import slot_objective, solve_exact
from resqnet.eval.metrics import validate_assignment
from resqnet.eval.pair_score import score_matrix
from resqnet.eval.scenarios import make_suite_scenario, make_toy_scenario

HEURISTICS = ["greedy_nearest", "hungarian_distance", "teacher_hungarian", "round_robin", "greedy_delta_j"]
INSTANCES = [(1030 + k, U, I) for k, (U, I) in enumerate([(10, 6), (20, 10), (12, 12), (30, 13), (8, 4), (25, 16)])]


def _scores(scn):
    return score_matrix(scn.units, scn.incidents, scn.dist_km)


def _feasible(scn, a):
    validate_assignment(a, scn.n_units, scn.n_incidents)
    slots = scn.slots()
    count = {}
    for u, i in a:
        ag = scn.units[u]["agency"]
        assert ag in slots[i]
        count[(i, ag)] = count.get((i, ag), 0) + 1
    assert all(n <= slots[i][ag] for (i, ag), n in count.items())


@pytest.mark.parametrize("seed,U,I", INSTANCES)
@pytest.mark.parametrize("objective", ["linear", "synergy"])
def test_mip_dominates_heuristics(seed, U, I, objective):
    scn = make_suite_scenario(seed, U, I)
    S = _scores(scn)
    a, info = solve_exact(scn, S, objective=objective)
    assert info["status"] == 0
    _feasible(scn, a)
    syn = objective == "synergy"
    opt = slot_objective(scn, a, S, synergy=syn)
    assert opt == pytest.approx(info["objective"], abs=1e-6)
    for m in HEURISTICS:
        h, _ = B.run_method(m, scn)
        assert slot_objective(scn, h, S, synergy=syn) <= opt + 1e-6, m


@pytest.mark.parametrize("seed,U,I", INSTANCES[:3])
def test_mip_dominates_resqnet(seed, U, I):
    pytest.importorskip("torch")
    scn = make_suite_scenario(seed, U, I)
    S = _scores(scn)
    for objective in ("linear", "synergy"):
        a, info = solve_exact(scn, S, objective=objective)
        opt = slot_objective(scn, a, S, synergy=objective == "synergy")
        for m in ("resqnet", "resqnet_mcfp"):
            h, _ = B.run_method(m, scn)
            assert slot_objective(scn, h, S, synergy=objective == "synergy") <= opt + 1e-6, (m, objective)


def _brute_force(scn, S, synergy):
    best = 0.0
    for choice in itertools.product(range(-1, scn.n_incidents), repeat=scn.n_units):
        a = [(u, i) for u, i in enumerate(choice) if i >= 0]
        best = max(best, slot_objective(scn, a, S, synergy=synergy))
    return best


@pytest.mark.parametrize("seed", [1040, 1041, 1042])
def test_mip_equals_brute_force_on_tiny_instances(seed):
    rng = np.random.default_rng(seed)
    agencies = [int(x) for x in rng.integers(0, 3, size=5)]
    incs = [(str(t), int(s)) for t, s in zip(rng.choice(["fire", "accident", "natural_disaster"], size=2), rng.integers(4, 6, size=2))]
    scn = make_toy_scenario(agencies, incs, rng.uniform(0.2, 8.0, size=(5, 2)))
    S = _scores(scn)
    for objective in ("linear", "synergy"):
        a, info = solve_exact(scn, S, objective=objective)
        assert slot_objective(scn, a, S, synergy=objective == "synergy") == pytest.approx(
            _brute_force(scn, S, objective == "synergy"), abs=1e-9)


def test_slot_objective_ignores_excess_and_mismatched_units():
    # critical fire needs fire x2 + medical x1
    scn = make_toy_scenario([1, 1, 1, 0, 2], [("fire", 5)], [[1.0], [2.0], [3.0], [0.5], [1.0]])
    S = _scores(scn)
    full = slot_objective(scn, [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)], S)
    assert full == pytest.approx(S[0, 0] + S[1, 0] + S[4, 0])  # third fire unit and the police unit earn nothing
    syn = slot_objective(scn, [(0, 0), (1, 0), (4, 0)], S, synergy=True)
    assert syn == pytest.approx(1.10 * (S[0, 0] + S[1, 0] + S[4, 0]))


def test_exact_mip_method_skips_large_instances():
    scn = make_suite_scenario(1050, 30, 30)
    with pytest.raises(B.MethodSkipped):
        B.run_method("exact_mip", scn)
    small = make_suite_scenario(1051, 20, 10)
    a, meta = B.run_method("exact_mip_syn", small)
    assert meta["mip_status"] == 0
    _feasible(small, a)
