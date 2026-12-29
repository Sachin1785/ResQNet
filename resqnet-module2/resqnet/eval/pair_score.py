"""Analytic pair score with explicit weights.

This is `resqnet.core.scoring.normalized_analytic_pair_score` with the three weights passed in, so the
weight-sensitivity experiment can sweep them. With the default weights it returns exactly the same value
(tested in tests/test_eval_metrics.py). Every method that needs a pair score, the exact MIP and the
metric's effectiveness term use this module, so they all see the same numbers.

Torch-free.
"""
from __future__ import annotations

import numpy as np

from resqnet.core import scoring as _sc

AGENCY_ROLE = {0: "Police Officer", 1: "Fire Fighter", 2: "Paramedic"}
DEFAULT_WEIGHTS: tuple[float, float, float] = (_sc.W_DIST, _sc.W_ROLE, _sc.W_SEV)


def affinity_key(incident_type: str) -> str:
    """Role-affinity key of an incident type.

    Uses `resqnet.core.scoring.canonical_affinity_key` when it exists (added by the allocator fixes, spec
    section 2); otherwise maps the canonical `disaster` to the DB/affinity key `natural_disaster`.
    Scenarios in this package already use the DB keys, so both paths give the same result here.
    """
    fn = getattr(_sc, "canonical_affinity_key", None)
    if fn is not None:
        return fn(incident_type)
    t = (incident_type or "other").lower()
    return "natural_disaster" if t == "disaster" else t


def components(dist_km: float, role: str, incident_type: str, severity_label: str) -> tuple[float, float, float]:
    """(s_dist, s_role, s_sev), each in [0, 1], exactly as in normalized_analytic_pair_score."""
    s_dist = _sc.distance_score(dist_km)
    raw_role = _sc.role_affinity_score(role, affinity_key(incident_type))
    s_role = min(1.0, max(0.0, (raw_role - _sc.ROLE_BASE_NONMATCH) / (_sc.ROLE_TOP - _sc.ROLE_BASE_NONMATCH)))
    raw_sev = _sc.severity_weight(severity_label)
    s_sev = min(1.0, max(0.0, (raw_sev - 0.8) / (3.0 - 0.8)))
    return s_dist, s_role, s_sev


def pair_score(dist_km: float, role: str, incident_type: str, severity_label: str,
               weights: tuple[float, float, float] | None = None) -> float:
    w_d, w_r, w_s = weights or DEFAULT_WEIGHTS
    s_d, s_r, s_s = components(dist_km, role, incident_type, severity_label)
    return w_d * s_d + w_r * s_r + w_s * s_s


def score_matrix(units: list[dict], incidents: list[dict], dist_km: np.ndarray,
                 weights: tuple[float, float, float] | None = None) -> np.ndarray:
    """[U, I] pair scores (vectorised; same values as pair_score)."""
    w_d, w_r, w_s = weights or DEFAULT_WEIGHTS
    d = np.maximum(np.asarray(dist_km, dtype=float), 0.0)
    s_dist = 1.0 / (1.0 + d)
    U, I = len(units), len(incidents)
    s_role = np.zeros((U, I))
    s_sev = np.zeros(I)
    roles = [u.get("role") or AGENCY_ROLE[int(u["agency"])] for u in units]
    uniq = sorted(set(roles))
    ridx = np.array([uniq.index(r) for r in roles], dtype=int)
    tables: dict[str, np.ndarray] = {}
    for ii, inc in enumerate(incidents):
        s_sev[ii] = components(0.0, "", inc["type"], inc["severity"])[2]
        if inc["type"] not in tables:  # s_role depends on (role, type) only
            tables[inc["type"]] = np.array([components(0.0, r, inc["type"], inc["severity"])[1] for r in uniq])
        if U:
            s_role[:, ii] = tables[inc["type"]][ridx]
    return w_d * s_dist + w_r * s_role + w_s * s_sev[None, :]


def weight_simplex(step: float = 0.1) -> list[tuple[float, float, float]]:
    """All (W_DIST, W_ROLE, W_SEV) with entries in {0, step, ..., 1} summing to 1 (66 points for step 0.1)."""
    n = int(round(1.0 / step))
    out = []
    for a in range(n + 1):
        for b in range(n + 1 - a):
            c = n - a - b
            out.append((round(a / n, 10), round(b / n, 10), round(c / n, 10)))
    return out
