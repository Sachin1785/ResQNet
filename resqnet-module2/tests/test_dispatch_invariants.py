"""Invariants of solve_rounds v2 (docs/research/ALLOCATION_EXPERIMENTS_SPEC.md s.2).

Torch-free: the analytic path of resqnet.core.dispatch_rounds imports numpy / scipy only, and the
neural-path tests replace _neural_preferences with a fixed matrix.
"""
import copy
import math
from collections import Counter

import numpy as np
import pytest

from resqnet.core import dispatch_rounds as dr
from resqnet.core.dispatch_rounds import solve_rounds
from resqnet.core.scoring import analytic_pair_score
from resqnet.core.slots import open_slots, target_team

TYPES = ["fire", "medical", "accident", "natural_disaster", "disaster", "other"]
SEVS = ["low", "medium", "high", "critical"]
ROLES = {0: "Police Officer", 1: "Fire Fighter", 2: "Paramedic"}
SEEDS = range(12)


def haversine(a, b):
    dlat = math.radians(b["lat"] - a["lat"])
    dlng = math.radians(b["lng"] - a["lng"])
    h = math.sin(dlat / 2) ** 2 + math.cos(math.radians(a["lat"])) * math.cos(math.radians(b["lat"])) * math.sin(dlng / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def scenario(seed, n_units=None, n_inc=None):
    rng = np.random.default_rng(seed)
    n_units = n_units or int(rng.integers(3, 25))
    n_inc = n_inc or int(rng.integers(1, 12))
    incidents = []
    for k in range(n_inc):
        assigned = [int(a) for a in rng.integers(0, 3, size=int(rng.integers(0, 2)))]
        incidents.append({"id": 100 + k, "type": str(rng.choice(TYPES)), "severity": str(rng.choice(SEVS)),
                          "lat": float(rng.uniform(18.9, 19.2)), "lng": float(rng.uniform(72.8, 73.0)),
                          "assigned_agencies": assigned})
    units = []
    for k in range(n_units):
        a = int(rng.integers(0, 3))
        units.append({"id": k + 1, "agency": a, "role": ROLES[a],
                      "lat": float(rng.uniform(18.9, 19.2)), "lng": float(rng.uniform(72.8, 73.0))})
    return incidents, units


def score_fn(person, incident, _present):
    return analytic_pair_score(haversine(person, incident), person["role"], incident["type"], incident["severity"])


def run(incidents, units, **kw):
    return solve_rounds(copy.deepcopy(incidents), copy.deepcopy(units), score_fn, max_rounds=kw.pop("max_rounds", 3), **kw)


def signature(matches):
    return [(m["round"], m["personnel"]["id"], m["incident"]["id"], round(m["score"], 7),
             round(m["marginal_synergy"], 7), round(m["neural_term"], 7)) for m in matches]


@pytest.mark.parametrize("use_slots", [True, False])
@pytest.mark.parametrize("seed", SEEDS)
def test_no_unit_assigned_twice(seed, use_slots):
    incidents, units = scenario(seed)
    matches = run(incidents, units, use_slots=use_slots, max_rounds=5)
    ids = [m["personnel"]["id"] for m in matches]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("seed", SEEDS)
def test_slot_counts_never_exceed_target_team(seed):
    incidents, units = scenario(seed, n_units=30)
    matches = run(incidents, units, use_slots=True, max_rounds=6)
    by_inc = {}
    for m in matches:
        by_inc.setdefault(m["incident"]["id"], Counter())[m["personnel"]["agency"]] += 1
    for inc in incidents:
        allowed = open_slots(target_team(inc["type"], inc["severity"]), inc["assigned_agencies"])
        for agency, n in by_inc.get(inc["id"], Counter()).items():
            assert n <= allowed.get(agency, 0), (inc, agency, n, allowed)


def test_full_team_is_not_overfilled_by_extra_units_of_the_same_agency():
    # critical fire needs {fire: 2, medical: 1}; five fire trucks and a police car are free.
    inc = [{"id": 1, "type": "fire", "severity": "critical", "lat": 19.0, "lng": 72.9, "assigned_agencies": []}]
    units = [{"id": k, "agency": 1, "role": "Fire Fighter", "lat": 19.0 + 0.001 * k, "lng": 72.9} for k in range(1, 6)]
    units.append({"id": 9, "agency": 0, "role": "Police Officer", "lat": 19.0, "lng": 72.9})
    matches = run(inc, units, max_rounds=10)
    agencies = Counter(m["personnel"]["agency"] for m in matches)
    assert agencies[1] == 2
    assert agencies[0] == 0


@pytest.mark.parametrize("seed", SEEDS)
def test_one_unit_per_incident_without_slots(seed):
    incidents, units = scenario(seed)
    matches = run(incidents, units, use_slots=False, max_rounds=5)
    per_inc = Counter(m["incident"]["id"] for m in matches)
    assert all(n == 1 for n in per_inc.values())
    # analytic scores are > 0 for every pair, so every incident is served while units last
    assert len(matches) == min(len(units), len(incidents))


@pytest.mark.parametrize("seed", SEEDS)
def test_deterministic(seed):
    incidents, units = scenario(seed)
    a = run(incidents, units)
    b = run(incidents, units)
    assert signature(a) == signature(b)


@pytest.mark.parametrize("seed", SEEDS)
def test_use_synergy_false_equals_unit_marginal_synergy(seed, monkeypatch):
    incidents, units = scenario(seed, n_units=20)
    off = run(incidents, units, use_synergy=False, max_rounds=4)
    monkeypatch.setattr(dr, "marginal_synergy", lambda present, agency: 1.0)
    patched = run(incidents, units, use_synergy=True, max_rounds=4)
    assert signature(off) == signature(patched)


def test_synergy_is_applied_when_on():
    # accident/critical needs police + 2 medical; once police is present, adding medical is a new category.
    inc = [{"id": 1, "type": "accident", "severity": "critical", "lat": 19.0, "lng": 72.9, "assigned_agencies": [0]}]
    units = [{"id": 1, "agency": 2, "role": "Paramedic", "lat": 19.0, "lng": 72.9}]
    on = run(inc, units)
    off = run(inc, units, use_synergy=False)
    assert on[0]["marginal_synergy"] == pytest.approx(1.10)
    assert off[0]["marginal_synergy"] == pytest.approx(1.0)
    assert on[0]["score"] == pytest.approx(off[0]["score"] * 1.10, rel=1e-5)


# ------------------------------------------------------------------ neural path (torch-free fakes)
RAW = {1: 10.0, 2: 2.0}  # unit 1 (police, off-slot on a medical call) has the highest raw score


def raw_score(person, _incident, _present):
    return RAW[person["id"]]


def test_normaliser_is_taken_from_unmasked_matrix_once_per_round(monkeypatch):
    calls = []

    def fake_prefs(neural_scorer, emb, personnel, incidents, p_idx, i_idx, dist, open_, present):
        calls.append((list(p_idx), list(i_idx)))
        return np.full((len(p_idx), len(i_idx)), 0.5)

    monkeypatch.setattr(dr, "_neural_preferences", fake_prefs)
    inc = [{"id": 7, "type": "medical", "severity": "low", "assigned_agencies": []}]  # target {medical: 1}
    units = [{"id": 1, "agency": 0, "role": "Police Officer"}, {"id": 2, "agency": 2, "role": "Paramedic"}]
    m = solve_rounds(inc, units, raw_score, max_rounds=3, neural_scorer=object(), gcn_embeddings=object(),
                     pair_dist_km=object(), neural_blend=0.3)
    assert [x["personnel"]["id"] for x in m] == [2]
    # max_s = 10 (from the unmasked matrix, including the off-slot police pair):
    #   0.7 * 2 + 0.3 * 10 * 0.5 = 2.9
    # max_s after masking would give 0.7 * 2 + 0.3 * 2 * 0.5 = 1.7, and the v1 in-loop recompute 2.675.
    assert m[0]["score"] == pytest.approx(2.9, rel=1e-6)
    assert m[0]["neural_term"] == pytest.approx(0.5)
    assert calls == [([0, 1], [0])]  # one round: the incident is full afterwards


def test_neural_preferences_refresh_each_round(monkeypatch):
    calls = []

    def fake_prefs(neural_scorer, emb, personnel, incidents, p_idx, i_idx, dist, open_, present):
        calls.append((list(p_idx), list(i_idx), {k: dict(v) for k, v in open_.items()}))
        return np.full((len(p_idx), len(i_idx)), 0.5)

    monkeypatch.setattr(dr, "_neural_preferences", fake_prefs)
    # critical medical needs two paramedics -> one per round, two rounds
    inc = [{"id": 7, "type": "medical", "severity": "critical", "assigned_agencies": []}]
    units = [{"id": 1, "agency": 2, "role": "Paramedic"}, {"id": 2, "agency": 2, "role": "Paramedic"},
             {"id": 3, "agency": 0, "role": "Police Officer"}]
    scores = {1: 3.0, 2: 2.0, 3: 1.0}
    kw = dict(max_rounds=3, neural_scorer=object(), gcn_embeddings=object(), pair_dist_km=object())

    m = solve_rounds(copy.deepcopy(inc), copy.deepcopy(units), lambda p, i, s: scores[p["id"]], **kw)
    assert [(x["round"], x["personnel"]["id"]) for x in m] == [(1, 1), (2, 2)]
    assert [c[0] for c in calls] == [[0, 1, 2], [1, 2]]          # remaining personnel only
    assert calls[0][2][7][2] == 2 and calls[1][2][7][2] == 1      # current open slots

    calls.clear()
    solve_rounds(copy.deepcopy(inc), copy.deepcopy(units), lambda p, i, s: scores[p["id"]],
                 refresh_neural_each_round=False, **kw)
    assert [c[0] for c in calls] == [[0, 1, 2]]                  # computed once, for everyone


def test_non_positive_pairs_do_not_displace_positive_ones():
    # Unit 1 is excluded everywhere (negative scores, as the backend worker does with -1e6). A plain
    # Hungarian on S must still match unit 1 and would pick (1->2, 2->1) = -0.5 over
    # (1->1, 2->2) = -1e6 + 0.6, sending unit 2 to its worse incident. v2 solves on max(S, 0).
    incs = [{"id": 1, "type": "medical", "severity": "low", "assigned_agencies": []},
            {"id": 2, "type": "medical", "severity": "low", "assigned_agencies": []}]
    units = [{"id": 1, "agency": 2, "role": "Paramedic"}, {"id": 2, "agency": 2, "role": "Paramedic"}]
    table = {(1, 1): -1e6, (1, 2): -1.0, (2, 1): 0.5, (2, 2): 0.6}
    m = solve_rounds(incs, units, lambda p, i, s: table[(p["id"], i["id"])], max_rounds=1)
    assert [(x["personnel"]["id"], x["incident"]["id"]) for x in m] == [(2, 2)]


def test_empty_inputs():
    assert solve_rounds([], [], score_fn) == []
    incidents, units = scenario(0)
    assert solve_rounds(incidents, [], score_fn) == []
    assert solve_rounds([], units, score_fn) == []
