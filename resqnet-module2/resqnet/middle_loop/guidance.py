"""MCFP regional guidance for solve_rounds (docs/research/ALLOCATION_EXPERIMENTS_SPEC.md, section 3).

HighLevelPlanner.solve_mcfp(supplies, demands, costs) returns flows f[a][b]: how many units of
region a the min-cost flow sends to region b. Guidance turns those flows into integer quotas and,
inside every round of solve_rounds, multiplies the score of a pair (unit in region a, incident in
region b) by

    (1 + QUOTA_BONUS)              while used[a][b] < q[a][b]
    1 / (1 + STRATEGIC_PENALTY)    once used[a][b] >= q[a][b] > 0   (quota used up)
                                   or if q[a][b] == 0 and a != b     (no flow planned a -> b)
    1                              if q[a][a] == 0 (same region, no quota), or a region is unknown (< 0)

`used` counts the units of region a already committed to incidents of region b in earlier rounds of
the same solve_rounds call. Quotas are checked at the start of each round, so one round can commit
several units on the same (a, b) edge; the next round sees the updated count.

This is a fixed rule. Nothing here is learned, and it is not multi-agent reinforcement learning,
whatever older names in the code base (MARLController) suggest.
"""
import numpy as np

QUOTA_BONUS = 0.2
STRATEGIC_PENALTY = 2.0


def flows_to_quotas(mcfp_flows) -> np.ndarray:
    """q[a][b] = round(f[a][b]) (half up), as non-negative integers. Requires a square matrix."""
    f = np.asarray(mcfp_flows, dtype=float)
    if f.ndim != 2 or f.shape[0] != f.shape[1]:
        raise ValueError(f"mcfp_flows must be a square [R, R] matrix, got shape {f.shape}")
    if not np.all(np.isfinite(f)):
        raise ValueError("mcfp_flows contains non-finite values")
    return np.maximum(np.floor(f + 0.5), 0).astype(int)


def validate_regions(personnel_regions, incident_regions, n_personnel, n_incidents, n_regions):
    """Raise ValueError unless both region lists exist, match their entity lists and fit the flow matrix.

    Region ids are ints in [0, n_regions); a negative id means "unknown" and gets no guidance.
    Returns (personnel_regions, incident_regions) as int arrays.
    """
    if personnel_regions is None or incident_regions is None:
        raise ValueError("mcfp_guidance=True needs personnel_regions and incident_regions")
    pr = np.asarray(list(personnel_regions), dtype=int)
    ir = np.asarray(list(incident_regions), dtype=int)
    if len(pr) != n_personnel:
        raise ValueError(f"personnel_regions has {len(pr)} entries for {n_personnel} personnel")
    if len(ir) != n_incidents:
        raise ValueError(f"incident_regions has {len(ir)} entries for {n_incidents} incidents")
    for name, arr in (("personnel_regions", pr), ("incident_regions", ir)):
        if arr.size and arr.max() >= n_regions:
            raise ValueError(f"{name} contains region {int(arr.max())} but mcfp_flows has {n_regions} regions")
    return pr, ir


def guidance_multipliers(p_regions, i_regions, quotas, used,
                         quota_bonus: float = QUOTA_BONUS, penalty: float = STRATEGIC_PENALTY) -> np.ndarray:
    """[len(p_regions), len(i_regions)] multiplicative factors for the rule in the module docstring."""
    p_regions = np.asarray(p_regions, dtype=int)
    i_regions = np.asarray(i_regions, dtype=int)
    mult = np.ones((len(p_regions), len(i_regions)), dtype=np.float64)
    bonus = 1.0 + quota_bonus
    pen = 1.0 / (1.0 + penalty)
    for pi, a in enumerate(p_regions):
        if a < 0:
            continue
        for ii, b in enumerate(i_regions):
            if b < 0:
                continue
            q = quotas[a, b]
            if used[a, b] < q:
                mult[pi, ii] = bonus
            elif q > 0 or a != b:
                mult[pi, ii] = pen
    return mult


class QuotaGuidance:
    """Per-call quota state used by solve_rounds when mcfp_guidance=True."""

    def __init__(self, mcfp_flows, personnel_regions, incident_regions, n_personnel, n_incidents,
                 quota_bonus: float = QUOTA_BONUS, penalty: float = STRATEGIC_PENALTY):
        if mcfp_flows is None:
            raise ValueError("mcfp_guidance=True needs mcfp_flows (HighLevelPlanner.solve_mcfp output)")
        self.quotas = flows_to_quotas(mcfp_flows)
        n = self.quotas.shape[0]
        self.p_regions, self.i_regions = validate_regions(personnel_regions, incident_regions,
                                                          n_personnel, n_incidents, n)
        self.used = np.zeros_like(self.quotas)
        self.quota_bonus = quota_bonus
        self.penalty = penalty

    def multipliers(self, personnel_idx, incident_idx) -> np.ndarray:
        """Factors for the sub-matrix of original personnel indices x original incident indices."""
        return guidance_multipliers(self.p_regions[list(personnel_idx)], self.i_regions[list(incident_idx)],
                                    self.quotas, self.used, self.quota_bonus, self.penalty)

    def record(self, personnel_i: int, incident_i: int) -> None:
        a, b = self.p_regions[personnel_i], self.i_regions[incident_i]
        if a >= 0 and b >= 0:
            self.used[a, b] += 1


def apply_quota_guidance(score_matrix, mcfp_flows, personnel_regions, incident_regions, used=None,
                         quota_bonus: float = QUOTA_BONUS, penalty: float = STRATEGIC_PENALTY) -> np.ndarray:
    """One-shot version: score_matrix [P, I] times the guidance factors (used defaults to zeros)."""
    S = np.asarray(score_matrix, dtype=np.float64)
    if mcfp_flows is None:
        return S.copy()
    quotas = flows_to_quotas(mcfp_flows)
    pr, ir = validate_regions(personnel_regions, incident_regions, S.shape[0], S.shape[1], quotas.shape[0])
    used = np.zeros_like(quotas) if used is None else np.asarray(used, dtype=int)
    return S * guidance_multipliers(pr, ir, quotas, used, quota_bonus, penalty)
