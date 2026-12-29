"""Exact optimum of the slot-capacity assignment problem on small instances (HiGHS via scipy.optimize.milp).

Which objective is optimal
--------------------------
`solve_rounds` matches units to incidents round by round with Hungarian on pair scores, inside team slots,
with a path-dependent marginal synergy factor (units whose agency has no open slot are infeasible since v2,
SLOT_MISMATCH_FACTOR = 0). Its running total is therefore not a fixed function of the final assignment. To get a well-defined optimum we
use the objective `solve_rounds` approximates, defined on the final assignment only:

    slot_objective(A) = sum over incidents i, over agencies a in i's team, of the scores w[u, i] of the
                        best slots_i[a] units of agency a that A sends to i.

Units beyond an agency's slot count, and units of an agency the team does not need, earn nothing.
w[u, i] is the analytic pair score (pair_score.score_matrix) on the distances the methods see, at the
pre-registered weights: the same score_fn the resqnet methods give solve_rounds.

* objective="linear" (method key `exact_mip`): maximise slot_objective subject to each unit at most one
  incident and per-incident per-agency slot capacities. This is a bipartite b-matching; the MIP is exact.
* objective="synergy" (method key `exact_mip_syn`): maximise sum_i SYN(n_i) * (slot score of i), where
  n_i is the number of distinct agencies filling at least one slot of i and SYN = (1, 1, 1.10, 1.15).
  The product is linearised exactly with presence binaries y_ia <= sum_u x_ui, a one-hot z_ik over
  n_i = k (sum_k k z_ik = sum_a y_ia) and v_ik <= slot score of i, v_ik <= M_i z_ik; maximise
  sum_k SYN(k) v_ik. Because SYN is increasing, the optimiser sets y to the true presence.

Because any assignment's counted pairs form a feasible MIP solution, OPT >= slot_objective(A) for every
method's assignment A (multi-unit or one-to-one, slot-aware or not). The optimality gap
(OPT - value) / OPT is therefore >= 0 whenever HiGHS proves optimality (status 0).

The MIP does not optimise J; J of the exact_mip assignment is reported like any other method.
"""
from __future__ import annotations

import time

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix

from .metrics import SYNERGY
from .pair_score import score_matrix
from .scenarios import Scenario

MAX_VARS = 400  # spec section 5: U * I <= 400


def slot_objective(scn: Scenario, assignment, scores: np.ndarray, synergy: bool = False) -> float:
    """Value of an assignment under the slot objective (see module docstring)."""
    by_inc: dict[int, dict[int, list[float]]] = {}
    for u, i in assignment:
        a = scn.units[u]["agency"]
        by_inc.setdefault(int(i), {}).setdefault(a, []).append(float(scores[u, i]))
    total = 0.0
    slots = scn.slots()
    for i, per_ag in by_inc.items():
        s_i = 0.0
        n_ag = 0
        for a, vals in per_ag.items():
            cap = slots[i].get(a, 0)
            if cap <= 0:
                continue
            top = sorted(vals, reverse=True)[:cap]
            s_i += sum(top)
            n_ag += 1
        total += s_i * (SYNERGY[min(n_ag, 3)] if synergy else 1.0)
    return float(total)


def solve_exact(scn: Scenario, scores: np.ndarray, objective: str = "linear", time_limit_s: float = 60.0):
    """Returns (assignment, info). info: status (scipy milp status, 0 = optimal), objective, n_vars, runtime_ms."""
    if objective not in ("linear", "synergy"):
        raise ValueError("objective must be 'linear' or 'synergy'")
    t0 = time.perf_counter()
    slots = scn.slots()
    agency = [u["agency"] for u in scn.units]
    pairs = [(u, i) for i in range(scn.n_incidents) for u in range(scn.n_units) if slots[i].get(agency[u], 0) > 0]
    nx_ = len(pairs)
    if nx_ == 0:
        return [], {"status": 0, "objective": 0.0, "n_vars": 0, "runtime_ms": (time.perf_counter() - t0) * 1000}
    w = np.array([scores[u, i] for u, i in pairs], dtype=float)

    rows, cols, vals, lb, ub = [], [], [], [], []
    r = 0

    def add_row(entries, lo, hi):
        nonlocal r
        for c, v in entries:
            rows.append(r)
            cols.append(c)
            vals.append(v)
        lb.append(lo)
        ub.append(hi)
        r += 1

    by_unit: dict[int, list[int]] = {}
    by_inc_ag: dict[tuple[int, int], list[int]] = {}
    by_inc: dict[int, list[int]] = {}
    for k, (u, i) in enumerate(pairs):
        by_unit.setdefault(u, []).append(k)
        by_inc_ag.setdefault((i, agency[u]), []).append(k)
        by_inc.setdefault(i, []).append(k)
    for ks in by_unit.values():
        add_row([(k, 1.0) for k in ks], -np.inf, 1.0)
    for (i, a), ks in by_inc_ag.items():
        add_row([(k, 1.0) for k in ks], -np.inf, float(slots[i][a]))

    n_total = nx_
    c = list(-w)
    integrality = [1] * nx_
    lo_b = [0.0] * nx_
    hi_b = [1.0] * nx_
    if objective == "synergy":
        c = [0.0] * nx_  # value comes only through v_ik
        for i, ks in by_inc.items():
            team = sorted(slots[i])
            y = {a: n_total + j for j, a in enumerate(team)}
            n_total += len(team)
            kmax = len(team)
            z = {k: n_total + k for k in range(kmax + 1)}
            n_total += kmax + 1
            v = {k: n_total + k for k in range(kmax + 1)}
            n_total += kmax + 1
            M = sum(slots[i][a] for a in team) * float(max(w[kk] for kk in ks))
            c += [0.0] * len(team) + [0.0] * (kmax + 1) + [-float(SYNERGY[min(k, 3)]) for k in range(kmax + 1)]
            integrality += [1] * len(team) + [1] * (kmax + 1) + [0] * (kmax + 1)
            lo_b += [0.0] * (len(team) + 2 * (kmax + 1))
            hi_b += [1.0] * len(team) + [1.0] * (kmax + 1) + [M] * (kmax + 1)
            for a in team:  # y_ia <= sum_{u in a} x_ui
                add_row([(y[a], 1.0)] + [(k, -1.0) for k in by_inc_ag.get((i, a), [])], -np.inf, 0.0)
            add_row([(z[k], 1.0) for k in z], 1.0, 1.0)  # one-hot
            add_row([(z[k], float(k)) for k in z] + [(y[a], -1.0) for a in team], 0.0, 0.0)
            for k in range(kmax + 1):
                add_row([(v[k], 1.0)] + [(kk, -w[kk]) for kk in ks], -np.inf, 0.0)  # v_ik <= slot score
                add_row([(v[k], 1.0), (z[k], -M)], -np.inf, 0.0)                      # v_ik <= M z_ik

    A = coo_matrix((vals, (rows, cols)), shape=(r, n_total)).tocsr()
    res = milp(c=np.array(c), constraints=LinearConstraint(A, np.array(lb), np.array(ub)),
               integrality=np.array(integrality), bounds=Bounds(np.array(lo_b), np.array(hi_b)),
               options={"time_limit": float(time_limit_s), "disp": False, "mip_rel_gap": 1e-9})
    assignment = []
    if res.x is not None:
        xs = np.round(res.x[:nx_]).astype(int)
        assignment = [pairs[k] for k in range(nx_) if xs[k] == 1]
    info = {"status": int(res.status), "objective": float(-res.fun) if res.fun is not None else float("nan"),
            "n_vars": int(n_total), "runtime_ms": (time.perf_counter() - t0) * 1000,
            "mip_gap": float(getattr(res, "mip_gap", float("nan")) or 0.0)}
    return assignment, info


def exact_mip_method(scn: Scenario, objective: str = "linear", max_vars: int = MAX_VARS,
                     time_limit_s: float = 60.0, **_):
    """Method wrapper (common signature). Always uses the pre-registered weights (the objective is fixed)."""
    from .baselines import MethodSkipped

    if scn.n_units * scn.n_incidents > max_vars:
        raise MethodSkipped(f"exact_mip only for U*I <= {max_vars} (got {scn.n_units}x{scn.n_incidents})")
    scores = score_matrix(scn.units, scn.incidents, scn.dist_km)
    assignment, info = solve_exact(scn, scores, objective=objective, time_limit_s=time_limit_s)
    return assignment, {"multi_unit": True, "mip_status": float(info["status"]),
                        "mip_objective": info["objective"], "mip_vars": float(info["n_vars"])}
