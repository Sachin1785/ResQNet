"""Metrics, scenarios and config loader of resqnet.eval (torch-free except the utility cross-check)."""
import math
from pathlib import Path

import numpy as np
import pytest

from resqnet.core.scoring import normalized_analytic_pair_score
from resqnet.eval import metrics as M
from resqnet.eval.pair_score import DEFAULT_WEIGHTS, pair_score, score_matrix, weight_simplex
from resqnet.eval.scenarios import make_suite_scenario, make_toy_scenario, mcfp_inputs

CONFIG_DIR = Path(__file__).resolve().parents[1] / "experiments" / "configs"


def toy():
    # units: police, fire, medical, medical; incidents: critical fire, low medical
    d = [[1.0, 3.0], [0.5, 4.0], [2.0, 0.5], [6.0, 1.0]]
    return make_toy_scenario([0, 1, 2, 2], [("fire", 5), ("medical", 1)], d)


# ------------------------------------------------------------------------------------------------ J, G

def test_empty_assignment_scores_zero():
    m = M.compute_metrics(toy(), [])
    assert m["J"] == 0.0
    assert m["G"] == 1.0
    assert m["E"] == 0.0 and m["S"] == 0.0 and m["min_f"] == 0.0
    assert math.isnan(m["dist_mean"])
    assert m["n_pairs"] == 0


def test_gini_rules():
    assert M.gini(np.zeros(5)) == 1.0
    assert M.gini(np.ones(4)) == pytest.approx(0.0)
    assert M.gini(np.array([0.0, 0.0, 0.0, 1.0])) == pytest.approx(0.75)
    x = np.random.default_rng(0).random(9)
    pairwise = np.abs(x[:, None] - x[None, :]).sum() / (2 * x.size * x.sum())
    assert M.gini(x) == pytest.approx(pairwise)


def test_empty_never_beats_nonempty_constructed():
    scn = toy()
    j0 = M.compute_metrics(scn, [])["J"]
    for a in ([(0, 0)], [(3, 1)], [(1, 0), (2, 0)], [(1, 0), (2, 1)], [(0, 0), (1, 0), (2, 0), (3, 1)]):
        assert M.compute_metrics(scn, a)["J"] > j0


def test_empty_never_beats_nonempty_random():
    scn = make_suite_scenario(1000, 12, 6)
    rng = np.random.default_rng(1)
    for _ in range(50):
        k = int(rng.integers(1, scn.n_units + 1))
        units = rng.choice(scn.n_units, size=k, replace=False)
        a = [(int(u), int(rng.integers(scn.n_incidents))) for u in units]
        m = M.compute_metrics(scn, a)
        assert 0.0 < m["J"] <= 1.0
        assert 0.0 <= m["G"] <= 1.0


def test_j_formula_and_coverage():
    scn = toy()
    m = M.compute_metrics(scn, [(1, 0), (2, 1)])
    assert m["S"] == 1.0
    assert m["J"] == pytest.approx(0.4 * m["E"] + 0.4 * (1 - m["G"]) * m["S"] + 0.2 * m["min_f"])
    m1 = M.compute_metrics(scn, [(1, 0)])
    assert m1["S"] == 0.5 and m1["min_f"] == 0.0


def test_slot_fill_and_unserved_critical():
    scn = toy()  # critical fire needs {fire: 2, medical: 1}; low medical needs {medical: 1}
    m = M.compute_metrics(scn, [(1, 0), (2, 0), (3, 1)])
    assert m["slot_fill"] == pytest.approx(3 / 4)
    assert m["unserved_critical"] == 0
    m = M.compute_metrics(scn, [(3, 1)])
    assert m["unserved_critical"] == 1
    m = M.compute_metrics(scn, [(0, 0)])  # police at a fire: no slot filled
    assert m["slot_fill"] == 0.0
    assert m["max_units_per_incident"] == 1


def test_distance_and_time_stats():
    scn = toy()
    m = M.compute_metrics(scn, [(1, 0), (2, 1)])
    assert m["dist_mean"] == pytest.approx((0.5 + 0.5) / 2)
    t_fire = 0.5 * 1000 / (M.AGENCY_SPEEDS_MPS[1] * 60)
    t_med = 0.5 * 1000 / (M.AGENCY_SPEEDS_MPS[2] * 60)
    assert m["time_mean"] == pytest.approx((t_fire + t_med) / 2)
    assert m["over_8min_share"] == 0.0
    assert m["units_used"] == 2


def test_invalid_assignment_rejected():
    with pytest.raises(ValueError):
        M.compute_metrics(toy(), [(0, 0), (0, 1)])
    with pytest.raises(ValueError):
        M.compute_metrics(toy(), [(9, 0)])


def test_utility_matches_torch_calculate_utility():
    torch = pytest.importorskip("torch")
    from resqnet.core import utility as U

    assert U.AGENCY_SPEEDS_MPS == M.AGENCY_SPEEDS_MPS
    assert U.DEFAULT_LAMBDA_PER_MIN == M.DEFAULT_LAMBDA_PER_MIN
    scn = make_suite_scenario(1001, 15, 8)
    rng = np.random.default_rng(2)
    units = rng.choice(scn.n_units, size=12, replace=False)
    a = [(int(u), int(rng.integers(scn.n_incidents))) for u in units]
    for lam in (0.0, 0.0513, 0.1054):
        ours, D = M.incident_utilities(scn, a, lam)
        alloc = torch.zeros((scn.n_incidents, scn.n_units))
        eff = torch.zeros_like(alloc)
        S = score_matrix(scn.units, scn.incidents, scn.eval_dist_km)
        for u, i in a:
            alloc[i, u] = 1.0
            eff[i, u] = float(S[u, i])
        ref = U.calculate_utility(alloc, eff, torch.tensor([x["agency"] for x in scn.units]),
                                  max_demand=torch.tensor(D, dtype=torch.float32),
                                  distance_matrix_km=torch.tensor(scn.eval_dist_km.T, dtype=torch.float32), lambda_decay=lam)
        np.testing.assert_allclose(ours, ref.numpy(), rtol=1e-4, atol=1e-5)


# ------------------------------------------------------------------------------------------ pair score

def test_pair_score_matches_core_at_default_weights():
    for d in (0.0, 1.3, 7.5):
        for role in ("Police Officer", "Fire Fighter", "Paramedic"):
            for t in ("fire", "medical", "accident", "natural_disaster", "other"):
                for s in ("low", "medium", "high", "critical"):
                    assert pair_score(d, role, t, s) == pytest.approx(normalized_analytic_pair_score(d, role, t, s))
    scn = make_suite_scenario(1002, 9, 5)
    S = score_matrix(scn.units, scn.incidents, scn.dist_km, DEFAULT_WEIGHTS)
    for u in range(scn.n_units):
        for i in range(scn.n_incidents):
            inc = scn.incidents[i]
            assert S[u, i] == pytest.approx(pair_score(scn.dist_km[u, i], scn.units[u]["role"], inc["type"], inc["severity"]))


def test_weight_simplex():
    w = weight_simplex(0.1)
    assert len(w) == 66
    assert all(abs(sum(x) - 1.0) < 1e-9 for x in w)
    assert (0.5, 0.3, 0.2) in w


# ----------------------------------------------------------------------------------------- scenarios

def test_scenario_deterministic_per_seed():
    a = make_suite_scenario(1000, 50, 30, closure_fraction=0.2)
    b = make_suite_scenario(1000, 50, 30, closure_fraction=0.2)
    assert a.fingerprint() == b.fingerprint()
    np.testing.assert_array_equal(a.dist_km, b.dist_km)
    assert a.units == b.units and a.incidents == b.incidents
    c = make_suite_scenario(1001, 50, 30, closure_fraction=0.2)
    assert c.fingerprint() != a.fingerprint()


def test_scenario_sizes_and_fields():
    for U, I in ((20, 10), (50, 30), (150, 150)):
        s = make_suite_scenario(1003, U, I)
        assert s.dist_km.shape == (U, I) and len(s.units) == U and len(s.incidents) == I
        assert np.all(np.isfinite(s.dist_km)) and np.all(s.dist_km >= 0)
        assert all(0 <= r < 9 for r in s.unit_regions + s.incident_regions)
        assert all(inc["demand"] == 2 * inc["severity_idx"] for inc in s.incidents)


def test_closures_nested_and_stale():
    base = make_suite_scenario(1004, 30, 15)
    c10 = make_suite_scenario(1004, 30, 15, closure_fraction=0.1)
    c30 = make_suite_scenario(1004, 30, 15, closure_fraction=0.3)
    assert c10.meta["n_edges_closed"] < c30.meta["n_edges_closed"]
    assert len(c30.edges) == base.meta["n_edges_full"] - c30.meta["n_edges_closed"]
    open10 = {tuple(e) for e in c10.edges}
    assert {tuple(e) for e in c30.edges} <= open10  # nested
    ok = ~c30.unreachable  # closing roads never shortens a path that still exists
    assert np.all(c30.eval_dist_km[ok] >= base.eval_dist_km[ok] - 1e-9)
    assert not base.unreachable.any()  # the base graph is one connected component
    st = make_suite_scenario(1004, 30, 15, closure_fraction=0.3, closure_info="stale")
    np.testing.assert_allclose(st.dist_km, base.dist_km)
    np.testing.assert_allclose(st.eval_dist_km, c30.eval_dist_km)


def test_surge_concentrates_incidents():
    s = make_suite_scenario(1005, 100, 60, surge=True)
    hot = s.meta["hot_cell"]
    share = np.mean([r == hot for r in s.incident_regions])
    assert share >= 0.7 - 1e-9


def test_mcfp_inputs_shapes():
    s = make_suite_scenario(1006, 40, 20)
    sup, dem, cost = mcfp_inputs(s)
    assert sup.shape == (9,) and dem.shape == (9,) and cost.shape == (9, 9)
    assert sup.sum() == 40
    assert np.all(np.diag(cost) == 0) and np.all(cost >= 0)


# ----------------------------------------------------------------------------------------- config

def test_seed_guard():
    from resqnet.eval.config import ConfigError, check_seeds, normalize_config, parse_seeds

    assert parse_seeds("1000-1003,1010") == [1000, 1001, 1002, 1003, 1010]
    base = {"experiment": "x", "sizes": [[10, 5]], "methods": ["greedy_nearest"]}
    assert normalize_config({**base, "seeds": "1000-1999"})["seeds"][-1] == 1999
    for bad in ("0-10", "200-249", "999", "1995-2005", [1000, 2000]):
        with pytest.raises(ConfigError):
            normalize_config({**base, "seeds": bad})
    with pytest.raises(ConfigError):
        normalize_config({**base, "seeds": "1000-1010"}, seeds_override="150-160")
    with pytest.raises(ConfigError):
        check_seeds([])


def test_config_loader_rejects_out_of_range_seed_file(tmp_path):
    pytest.importorskip("yaml")
    from resqnet.eval.config import ConfigError, load_config

    p = tmp_path / "bad.yaml"
    p.write_text("experiment: bad\nseeds: 200-249\nsizes: [[10, 5]]\nmethods: [round_robin]\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(p)


def test_shipped_configs_load_and_expand():
    pytest.importorskip("yaml")
    from resqnet.eval.config import expand_tasks, load_config, resolve_task

    files = sorted(CONFIG_DIR.glob("*.yaml"))
    assert {f.stem for f in files} >= {"smoke", "main", "ablation", "sensitivity_lambda", "sensitivity_weights",
                                       "road_closures", "surge", "scaling", "optimality_gap", "neural"}
    for f in files:
        cfg = load_config(f)
        assert all(1000 <= s <= 1999 for s in cfg["seeds"])
        tasks = expand_tasks(cfg)
        assert tasks and len({t.key for t in tasks}) == len(tasks)
        resolve_task(cfg, tasks[0])
    main = load_config(CONFIG_DIR / "main.yaml")
    assert len(main["seeds"]) == 1000
    lam = load_config(CONFIG_DIR / "sensitivity_lambda.yaml")
    t = next(t for t in expand_tasks(lam) if t.method_name == "greedy_delta_j" and "0.1054" in t.sweep_label)
    _, _, params, ev = resolve_task(lam, t)
    assert params["lam"] == ev["lambda"] == pytest.approx(0.1054)
    abl = load_config(CONFIG_DIR / "ablation.yaml")
    t = next(t for t in expand_tasks(abl) if t.method_name == "resqnet_lambda0")
    _, _, params, ev = resolve_task(abl, t)
    assert ev["lambda"] == 0.0 and params["lam"] == pytest.approx(0.0513)
