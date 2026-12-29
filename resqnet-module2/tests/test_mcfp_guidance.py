"""MCFP quota guidance (docs/research/ALLOCATION_EXPERIMENTS_SPEC.md s.3). Torch-free."""
import numpy as np
import pytest

from resqnet.core.dispatch_rounds import solve_rounds
from resqnet.middle_loop.guidance import (
    QUOTA_BONUS,
    STRATEGIC_PENALTY,
    apply_quota_guidance,
    flows_to_quotas,
    guidance_multipliers,
)
from resqnet.middle_loop.marl_controller import MARLController

BONUS = 1.0 + QUOTA_BONUS
PEN = 1.0 / (1.0 + STRATEGIC_PENALTY)


def medic(uid):
    return {"id": uid, "agency": 2, "role": "Paramedic"}


def table_score(table):
    return lambda p, i, _present: table[p["id"]]


def test_constants_match_spec():
    assert QUOTA_BONUS == 0.2
    assert STRATEGIC_PENALTY == 2.0


def test_flows_to_quotas_rounds_half_up_and_clips():
    q = flows_to_quotas([[0.49, 0.5], [1.5, -0.2]])
    assert q.tolist() == [[0, 1], [2, 0]]
    with pytest.raises(ValueError):
        flows_to_quotas([[1.0, 2.0]])


def test_multiplier_rule():
    quotas = np.array([[1, 1], [0, 0]])
    used = np.array([[0, 1], [0, 0]])
    m = guidance_multipliers([0, 1, -1], [0, 1], quotas, used)
    assert m[0, 0] == pytest.approx(BONUS)   # used 0 < quota 1
    assert m[0, 1] == pytest.approx(PEN)     # quota used up
    assert m[1, 0] == pytest.approx(PEN)     # quota 0, cross-region
    assert m[1, 1] == pytest.approx(1.0)     # quota 0, same region: neutral
    assert m[2].tolist() == [1.0, 1.0]       # unknown region: neutral


def test_quota_steers_a_cross_region_match():
    inc = [{"id": 1, "type": "medical", "severity": "low", "assigned_agencies": []}]  # region 1
    units = [medic(1), medic(2)]                       # unit 1 in region 0, unit 2 in region 1
    score = table_score({1: 0.9, 2: 1.0})
    flows = np.array([[0.0, 1.0], [0.0, 0.0]])         # plan: send one unit 0 -> 1

    plain = solve_rounds([dict(inc[0])], [dict(u) for u in units], score)
    assert [m["personnel"]["id"] for m in plain] == [2]

    guided = solve_rounds([dict(inc[0])], [dict(u) for u in units], score, mcfp_flows=flows, mcfp_guidance=True,
                          personnel_regions=[0, 1], incident_regions=[1])
    assert [m["personnel"]["id"] for m in guided] == [1]
    assert guided[0]["score"] == pytest.approx(0.9 * BONUS, rel=1e-6)


def test_penalty_applies_when_quota_is_zero():
    inc = [{"id": 1, "type": "medical", "severity": "low", "assigned_agencies": []}]  # region 1
    units = [medic(1), medic(2)]                       # unit 1 in region 0, unit 2 in region 1
    score = table_score({1: 1.0, 2: 0.5})
    flows = np.zeros((2, 2))

    plain = solve_rounds([dict(inc[0])], [dict(u) for u in units], score)
    assert [m["personnel"]["id"] for m in plain] == [1]

    guided = solve_rounds([dict(inc[0])], [dict(u) for u in units], score, mcfp_flows=flows, mcfp_guidance=True,
                          personnel_regions=[0, 1], incident_regions=[1])
    assert [m["personnel"]["id"] for m in guided] == [2]
    assert guided[0]["score"] == pytest.approx(0.5, rel=1e-6)   # same region, quota 0: unchanged


def test_quota_is_consumed_across_rounds():
    inc = [{"id": 1, "type": "medical", "severity": "critical", "assigned_agencies": []}]  # needs 2 medics
    units = [medic(1), medic(2)]                                  # both in region 0
    m = solve_rounds(inc, units, table_score({1: 1.0, 2: 0.8}), max_rounds=3,
                     mcfp_flows=np.array([[0.0, 1.0], [0.0, 0.0]]), mcfp_guidance=True,
                     personnel_regions=[0, 0], incident_regions=[1])
    assert [(x["round"], x["personnel"]["id"]) for x in m] == [(1, 1), (2, 2)]
    assert m[0]["score"] == pytest.approx(1.0 * BONUS, rel=1e-6)
    assert m[1]["score"] == pytest.approx(0.8 * PEN, rel=1e-6)   # quota 0->1 used up in round 1


def test_guidance_off_ignores_flows():
    inc = [{"id": 1, "type": "medical", "severity": "low", "assigned_agencies": []}]
    units = [medic(1), medic(2)]
    score = table_score({1: 1.0, 2: 0.5})
    a = solve_rounds([dict(inc[0])], [dict(u) for u in units], score)
    b = solve_rounds([dict(inc[0])], [dict(u) for u in units], score, strategic_controller=MARLController(),
                     mcfp_flows=np.zeros((2, 2)))   # what the backend worker passes today
    assert [(x["personnel"]["id"], x["score"]) for x in a] == [(x["personnel"]["id"], x["score"]) for x in b]


@pytest.mark.parametrize("kwargs", [
    dict(mcfp_flows=np.zeros((2, 2)), personnel_regions=None, incident_regions=[0]),
    dict(mcfp_flows=np.zeros((2, 2)), personnel_regions=[0, 1], incident_regions=None),
    dict(mcfp_flows=None, personnel_regions=[0, 1], incident_regions=[0]),
    dict(mcfp_flows=np.zeros((2, 2)), personnel_regions=[0], incident_regions=[0]),       # wrong length
    dict(mcfp_flows=np.zeros((2, 2)), personnel_regions=[0, 5], incident_regions=[0]),    # unknown region id
])
def test_value_error_when_regions_or_flows_missing(kwargs):
    inc = [{"id": 1, "type": "medical", "severity": "low", "assigned_agencies": []}]
    with pytest.raises(ValueError):
        solve_rounds(inc, [medic(1), medic(2)], table_score({1: 1.0, 2: 0.5}), mcfp_guidance=True, **kwargs)


def test_legacy_wrapper_is_deprecated_and_matches_guidance():
    S = np.array([[1.0, 2.0], [3.0, 4.0]])
    flows = np.array([[1.0, 0.0], [0.0, 0.0]])
    with pytest.warns(DeprecationWarning):
        out = MARLController().apply_strategic_guidance(S, flows, [0, 1], [0, 1])
    assert np.allclose(out, apply_quota_guidance(S, flows, [0, 1], [0, 1]))
    assert np.allclose(out, [[1.0 * BONUS, 2.0 * PEN], [3.0 * PEN, 4.0]])
