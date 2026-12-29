"""Multi-round Hungarian dispatch with team slots, marginal synergy, optional neural blend and
optional MCFP regional guidance (solve_rounds v2, docs/research/ALLOCATION_EXPERIMENTS_SPEC.md s.2-3).

The analytic path (no neural scorer) imports numpy and scipy only; torch is imported lazily inside
the neural branch and inside straight_line_km, so the allocator and its invariant tests run
without torch.
"""
import os

import numpy as np
from scipy.optimize import linear_sum_assignment

from resqnet.core.scoring import analytic_pair_score  # noqa: F401  (re-exported for older imports)
from resqnet.core.slots import open_slots, target_team
from resqnet.core.synergy import marginal_synergy
from resqnet.middle_loop.guidance import QuotaGuidance

MAX_ROUNDS = int(os.getenv("RESQNET_MAX_ROUNDS", "3"))

# Score multiplier for a unit whose agency has no open slot at the incident. v1 used 0.25, which
# let such pairs be committed and so over-filled teams (e.g. a third fire truck on a team that
# needs two, or a police unit on a medical call). v2 makes them infeasible: with use_slots=True a
# pair is committed only if the unit's agency still has an open slot. The name is kept for
# scripts/check_spec_constants.py.
SLOT_MISMATCH_FACTOR = 0.0

# With use_slots=False every incident has a single slot that any agency can fill (one-to-one).
GENERIC_SLOT = -1


def straight_line_km(personnel, incidents):
    """[U, I] haversine km as a torch tensor; 5 km where a position is unknown (the analytic default)."""
    import math

    import torch

    out = torch.full((len(personnel), len(incidents)), 5.0)
    for ui, p in enumerate(personnel):
        for ii, inc in enumerate(incidents):
            if None in (p.get("lat"), p.get("lng"), inc.get("lat"), inc.get("lng")):
                continue
            dlat = math.radians(inc["lat"] - p["lat"])
            dlng = math.radians(inc["lng"] - p["lng"])
            h = math.sin(dlat / 2) ** 2 + math.cos(math.radians(p["lat"])) * math.cos(math.radians(inc["lat"])) * math.sin(dlng / 2) ** 2
            out[ui, ii] = 2 * 6371.0 * math.asin(math.sqrt(h))
    return out


def _feature_slots(open_, use_slots):
    """Open-slot dicts in the form the featurizer expects ({agency: count}).

    With use_slots=False the single generic slot is shown as one open slot per agency (the scorer
    was trained with team slots; it has no notion of a generic slot).
    """
    if use_slots:
        return open_
    return {iid: ({0: 1, 1: 1, 2: 1} if slots.get(GENERIC_SLOT, 0) > 0 else {}) for iid, slots in open_.items()}


def _neural_preferences(neural_scorer, gcn_embeddings, personnel, incidents, p_idx, i_idx, dist_km, open_, present):
    """Neural preferences in [0, 1] for personnel[p_idx] x incidents[i_idx] as a float64 numpy array.

    gcn_embeddings has U + I rows (all personnel, then all incidents, in input order) and dist_km is
    [U, I]; both are sub-indexed, and the per-pair features are rebuilt from the current open slots
    and agencies present.
    """
    import torch

    from resqnet.inference.featurize import agency_onehot, incident_attr, pair_features

    p_idx, i_idx = list(p_idx), list(i_idx)
    U = len(personnel)
    units = [personnel[k] for k in p_idx]
    incs = [incidents[k] for k in i_idx]
    pi = torch.as_tensor(p_idx, dtype=torch.long)
    ii = torch.as_tensor(i_idx, dtype=torch.long)
    emb = torch.cat([gcn_embeddings[pi.to(gcn_embeddings.device)],
                     gcn_embeddings[(ii + U).to(gcn_embeddings.device)]], dim=0)
    dist = torch.as_tensor(dist_km, dtype=torch.float32)[pi][:, ii]
    inc_attr = torch.tensor([incident_attr(inc, open_[inc["id"]]) for inc in incs], dtype=torch.float32)
    pf = pair_features(units, incs, dist, open_, present)
    # The featurizer builds CPU tensors; NeuralScorer.try_load puts the scorer on CUDA when available.
    try:
        dev = next(neural_scorer.scorer.parameters()).device
    except (AttributeError, StopIteration, TypeError):
        dev = emb.device
    return np.asarray(neural_scorer.preferences(emb.to(dev), agency_onehot(units).to(dev), inc_attr.to(dev), pf.to(dev)),
                      dtype=np.float64)


def solve_rounds(incidents, personnel, score_fn, max_rounds=MAX_ROUNDS, neural_scorer=None, gcn_embeddings=None,
                 strategic_controller=None, mcfp_flows=None, pair_dist_km=None, neural_blend=0.3,
                 *,
                 use_slots: bool = True,
                 use_synergy: bool = True,
                 mcfp_guidance: bool = False,
                 personnel_regions=None, incident_regions=None,
                 refresh_neural_each_round: bool = True):
    """Multi-round Hungarian matching.

    Each round: build S[u, i] = score_fn(person, incident, agencies_present) for free personnel and
    incidents with an open slot; compute the normaliser max_s = max(1, max S) once, from this
    unmodified matrix; optionally blend the neural preference N (S <- (1-b) S + b max_s N); zero
    pairs whose agency has no open slot (use_slots) and multiply the rest by the marginal synergy
    (use_synergy); optionally apply MCFP quota guidance (mcfp_guidance); solve one Hungarian
    assignment on max(S, 0) and commit pairs with S > 0. Each incident gains at most one unit per
    round, each unit is used at most once per call.

    Arguments
      score_fn(person, incident, present_agencies) -> float. Scores <= 0 are never committed.
      neural_scorer, gcn_embeddings: both needed for the neural blend. gcn_embeddings has
        len(personnel) + len(incidents) rows in input order. pair_dist_km [U, I] (torch tensor or
        array) defaults to straight_line_km.
      strategic_controller: ignored (kept so older callers still work). Guidance lives in
        resqnet/middle_loop/guidance.py and is switched on with mcfp_guidance.
      mcfp_flows: [R, R] flows from HighLevelPlanner.solve_mcfp; used only if mcfp_guidance.
      use_slots: False gives every incident one generic slot any agency can fill (one-to-one).
      use_synergy: False fixes the marginal synergy multiplier at 1.0.
      mcfp_guidance: True applies regional quotas (needs mcfp_flows, personnel_regions,
        incident_regions; region lists align with personnel / incidents, negative = unknown).
        Raises ValueError if any of them is missing or inconsistent.
      refresh_neural_each_round: True recomputes neural preferences every round for the remaining
        personnel and open incidents with the current slots; False computes them once up front.

    Returns [{"round", "personnel", "incident", "score", "marginal_synergy", "neural_term"}, ...]
    where personnel / incident are the caller's dicts.
    """
    guidance = None
    if mcfp_guidance:
        guidance = QuotaGuidance(mcfp_flows, personnel_regions, incident_regions, len(personnel), len(incidents))

    present = {inc["id"]: set(inc.get("assigned_agencies", [])) for inc in incidents}
    open_ = {}
    for inc in incidents:
        if use_slots:
            tgt = target_team(inc.get("type", "other"), inc.get("severity", "medium"))
            open_[inc["id"]] = open_slots(tgt, inc.get("assigned_agencies", []))
        else:
            open_[inc["id"]] = {GENERIC_SLOT: 1}

    free = list(range(len(personnel)))  # indices into personnel
    matches = []

    use_neural = neural_scorer is not None and gcn_embeddings is not None and len(personnel) > 0 and len(incidents) > 0
    static_neural = None
    if use_neural:
        if pair_dist_km is None:
            pair_dist_km = straight_line_km(personnel, incidents)
        if not refresh_neural_each_round:
            static_neural = _neural_preferences(neural_scorer, gcn_embeddings, personnel, incidents,
                                                range(len(personnel)), range(len(incidents)), pair_dist_km,
                                                _feature_slots(open_, use_slots), present)

    for r in range(max_rounds):
        col_idx = [k for k, inc in enumerate(incidents) if sum(open_[inc["id"]].values()) > 0]
        if not col_idx or not free:
            break

        S = np.zeros((len(free), len(col_idx)), dtype=np.float32)
        for a, pk in enumerate(free):
            p = personnel[pk]
            for b, ik in enumerate(col_idx):
                inc = incidents[ik]
                S[a, b] = score_fn(p, inc, present[inc["id"]])

        # Normaliser for the neural term: once per round, from the unmodified score matrix.
        max_s = max(1.0, float(S.max()))

        N = None
        if use_neural:
            if refresh_neural_each_round:
                N = _neural_preferences(neural_scorer, gcn_embeddings, personnel, incidents, free, col_idx,
                                        pair_dist_km, _feature_slots(open_, use_slots), present)
            else:
                N = static_neural[np.ix_(free, col_idx)]
            S = ((1.0 - neural_blend) * S + neural_blend * max_s * N).astype(np.float32)

        # Slot feasibility and marginal synergy.
        synergy = np.ones_like(S)
        for a, pk in enumerate(free):
            agency = personnel[pk].get("agency", 2)
            for b, ik in enumerate(col_idx):
                iid = incidents[ik]["id"]
                if use_slots and open_[iid].get(agency, 0) == 0:
                    S[a, b] *= SLOT_MISMATCH_FACTOR
                    continue
                if use_synergy:
                    ms = marginal_synergy(frozenset(present[iid]), agency)
                    synergy[a, b] = ms
                    S[a, b] *= ms

        if guidance is not None:
            S *= guidance.multipliers(free, col_idx).astype(np.float32)

        # Pairs with S <= 0 are never committed, so they must not displace feasible pairs either.
        row_ind, col_ind = linear_sum_assignment(-np.maximum(S, 0.0))

        matched = set()
        for ri, ci in zip(row_ind, col_ind):
            if S[ri, ci] <= 0:
                continue
            pk, ik = free[ri], col_idx[ci]
            p, inc = personnel[pk], incidents[ik]
            iid = inc["id"]
            agency = p.get("agency", 2)
            present[iid].add(agency)
            if use_slots:
                open_[iid][agency] = max(0, open_[iid].get(agency, 0) - 1)
            else:
                open_[iid][GENERIC_SLOT] = 0
            if guidance is not None:
                guidance.record(pk, ik)
            matches.append({
                "round": r + 1,
                "personnel": p,
                "incident": inc,
                "score": float(S[ri, ci]),
                "marginal_synergy": float(synergy[ri, ci]),
                "neural_term": float(N[ri, ci]) if N is not None else 0.0,
            })
            matched.add(pk)

        if not matched:
            break  # nothing changed, so later rounds would repeat this one
        free = [k for k in free if k not in matched]

    return matches
