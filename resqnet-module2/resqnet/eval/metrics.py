"""Metrics of spec section 4 (docs/research/ALLOCATION_EXPERIMENTS_SPEC.md).

Per incident i: utility u_i, demand D_i = 2 * severity_index, fulfilment f_i = u_i / D_i.

    E      = sum(u_i) / sum(D_i)
    S      = (#incidents with at least one unit) / I
    G      = Gini of f over all incidents; G = 1 if sum(f) == 0   (v1 used 0, so an empty plan scored J = 0.40)
    min_f  = min_i f_i
    J      = 0.4 E + 0.4 (1 - G) S + 0.2 min_f                     (empty assignment -> J = 0)

plus slot_fill, unserved_critical, response distance/time mean and p90, share of responses over 8 min,
units_used, n_pairs, unreachable_pairs, max_units_per_incident (1 for a one-to-one plan). runtime_ms is
measured by the runner around the method call.

Utility is a numpy port of `resqnet.core.utility.calculate_utility` (allocation 0/1, effectiveness = analytic
pair score at the pre-registered weights on the actual road distance, sigmoid viability, alpha = 0.6, tiered
synergy over agencies present, survival exp(-lambda * mean transit minutes of the assigned units), capped at
D_i), exactly as the v1 evaluator called it. The port keeps metrics torch-free and fast enough for
Greedy-dJ; tests/test_eval_metrics.py checks it against the torch function when torch is installed.

Metrics always use `scenario.eval_dist_km` (actual roads) and the pre-registered score weights, whatever the
method saw or used, so methods are compared on one yardstick.
"""
from __future__ import annotations

import math
from typing import Iterable

import numpy as np

from resqnet.core.synergy import SYNERGY_TIERS

from .pair_score import DEFAULT_WEIGHTS, score_matrix
from .scenarios import Scenario, required_slots

# Copied from resqnet/core/utility.py (which imports torch at module level). The pre-registered values are
# also in configs/preregistered_evaluation_protocol.json; tests/test_eval_metrics.py asserts they still match
# utility.py when torch is available.
AGENCY_SPEEDS_MPS = {0: 16.5, 1: 11.0, 2: 14.0}
DEFAULT_LAMBDA_PER_MIN = 0.0513
SIGMOID_K = 5.0
VIABILITY = 0.5
ALPHA = 0.6
# Contribution factor of one allocated unit: (1 * sigmoid(K * (1 - 0.5))) ** alpha, as calculate_utility.
UNIT_GAIN = (1.0 / (1.0 + math.exp(-SIGMOID_K * (1.0 - VIABILITY)))) ** ALPHA
SYNERGY = np.array([SYNERGY_TIERS[min(k, max(SYNERGY_TIERS))] for k in range(4)], dtype=float)
J_WEIGHTS = (0.4, 0.4, 0.2)
OVER_MINUTES = 8.0
POPCOUNT = np.array([bin(m).count("1") for m in range(8)], dtype=int)

Assignment = list[tuple[int, int]]

# Direction of every reported metric (used by analysis for tests and bold-best in tables).
HIGHER_IS_BETTER = {
    "J": True, "E": True, "S": True, "G": False, "min_f": True, "slot_fill": True,
    "unserved_critical": False, "dist_mean": False, "dist_p90": False, "time_mean": False, "time_p90": False,
    "over_8min_share": False, "units_used": False, "n_pairs": False, "unreachable_pairs": False,
    "max_units_per_incident": False,
    "runtime_ms": False, "slot_objective": True, "slot_objective_syn": True,
    "opt_gap_pct": False, "opt_gap_syn_pct": False,
}


def validate_assignment(assignment: Iterable[tuple[int, int]], n_units: int, n_incidents: int) -> Assignment:
    """Ints, in range, no duplicate pairs, each unit at most once. Raises ValueError otherwise."""
    out: Assignment = []
    seen_units = set()
    for u, i in assignment:
        u, i = int(u), int(i)
        if not (0 <= u < n_units and 0 <= i < n_incidents):
            raise ValueError(f"pair ({u}, {i}) out of range for {n_units}x{n_incidents}")
        if u in seen_units:
            raise ValueError(f"unit {u} assigned more than once")
        seen_units.add(u)
        out.append((u, i))
    return out


def transit_minutes(dist_km: np.ndarray, agencies: np.ndarray) -> np.ndarray:
    """[U, I] minutes = km * 1000 / (speed_mps * 60), speed by agency (pre-registered speeds)."""
    speeds = np.array([AGENCY_SPEEDS_MPS.get(int(a), 14.0) for a in agencies], dtype=float)
    return np.asarray(dist_km, dtype=float) * 1000.0 / (speeds[:, None] * 60.0)


def gini(f: np.ndarray) -> float:
    """Gini of non-negative values; 1.0 when they sum to 0 (no service is maximally unequal)."""
    x = np.sort(np.asarray(f, dtype=float))
    n = x.size
    s = x.sum()
    if n == 0 or s <= 0.0:
        return 1.0
    idx = np.arange(1, n + 1)
    return float((2.0 * np.sum(idx * x) - (n + 1.0) * s) / (n * s))


def j_score(E: float, G: float, S: float, min_f: float) -> float:
    a, b, c = J_WEIGHTS
    return a * E + b * (1.0 - G) * S + c * min_f


def incident_utilities(scn: Scenario, assignment: Assignment, lam: float = DEFAULT_LAMBDA_PER_MIN,
                       dist_km: np.ndarray | None = None, eff: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """(u [I], D [I]) for a 0/1 allocation (numpy port of calculate_utility)."""
    I = scn.n_incidents
    d = scn.eval_dist_km if dist_km is None else dist_km
    if eff is None:
        eff = score_matrix(scn.units, scn.incidents, d, DEFAULT_WEIGHTS)
    agencies = np.array([u["agency"] for u in scn.units])
    t = transit_minutes(d, agencies)
    D = np.array([inc["demand"] for inc in scn.incidents], dtype=float)
    base = np.zeros(I)
    mask = np.zeros(I, dtype=int)
    tsum = np.zeros(I)
    cnt = np.zeros(I)
    for u, i in assignment:
        base[i] += eff[u, i] * UNIT_GAIN
        mask[i] |= 1 << int(agencies[u])
        tsum[i] += t[u, i]
        cnt[i] += 1
    avg_t = np.divide(tsum, cnt, out=np.zeros(I), where=cnt > 0)
    util = np.minimum(base * SYNERGY[POPCOUNT[mask]] * np.exp(-lam * avg_t), D)
    return util, D


def compute_metrics(scn: Scenario, assignment: Iterable[tuple[int, int]], lam: float = DEFAULT_LAMBDA_PER_MIN) -> dict[str, float]:
    """All per-scenario metrics for one assignment (list of (unit_idx, inc_idx)). NaN where undefined."""
    a = validate_assignment(assignment, scn.n_units, scn.n_incidents)
    I = scn.n_incidents
    u, D = incident_utilities(scn, a, lam)
    f = u / D
    served = np.zeros(I, dtype=bool)
    for _, i in a:
        served[i] = True
    E = float(u.sum() / D.sum())
    S = float(served.sum() / I)
    G = gini(f)
    min_f = float(f.min())
    out = {"J": j_score(E, G, S, min_f), "E": E, "S": S, "G": G, "min_f": min_f}

    slots = scn.slots()
    need = sum(sum(s.values()) for s in slots)
    filled = 0
    per_inc: dict[int, dict[int, int]] = {}
    for uu, i in a:
        ag = scn.units[uu]["agency"]
        per_inc.setdefault(i, {}).setdefault(ag, 0)
        per_inc[i][ag] += 1
    for i, s in enumerate(slots):
        got = per_inc.get(i, {})
        filled += sum(min(n, got.get(ag, 0)) for ag, n in s.items())
    out["slot_fill"] = float(filled / need) if need else math.nan
    out["unserved_critical"] = float(sum(1 for i, inc in enumerate(scn.incidents)
                                         if inc["severity"] == "critical" and not served[i]))

    if a:
        agencies = np.array([x["agency"] for x in scn.units])
        uu = np.array([p[0] for p in a])
        ii = np.array([p[1] for p in a])
        dist = scn.eval_dist_km[uu, ii]
        tmin = transit_minutes(scn.eval_dist_km, agencies)[uu, ii]
        out.update({"dist_mean": float(dist.mean()), "dist_p90": float(np.percentile(dist, 90)),
                    "time_mean": float(tmin.mean()), "time_p90": float(np.percentile(tmin, 90)),
                    "over_8min_share": float(np.mean(tmin > OVER_MINUTES)),
                    "unreachable_pairs": float(scn.unreachable[uu, ii].sum())})
    else:
        out.update({k: math.nan for k in ("dist_mean", "dist_p90", "time_mean", "time_p90", "over_8min_share")})
        out["unreachable_pairs"] = 0.0
    out["units_used"] = float(len({p[0] for p in a}))
    out["n_pairs"] = float(len(a))
    out["max_units_per_incident"] = float(max((sum(v.values()) for v in per_inc.values()), default=0))
    return out


def required_slot_total(scn: Scenario) -> int:
    return int(sum(sum(required_slots(inc).values()) for inc in scn.incidents))
