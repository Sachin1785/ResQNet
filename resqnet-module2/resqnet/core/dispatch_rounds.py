import os
import torch
import numpy as np
from scipy.optimize import linear_sum_assignment
from resqnet.core.synergy import marginal_synergy
from resqnet.core.slots import target_team, open_slots
from resqnet.core.scoring import analytic_pair_score

MAX_ROUNDS = int(os.getenv("RESQNET_MAX_ROUNDS", "3"))
SLOT_MISMATCH_FACTOR = 0.25

def straight_line_km(personnel, incidents):
    """[U, I] haversine km; 5 km where a position is unknown (matches the analytic default)."""
    import math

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


def solve_rounds(incidents, personnel, score_fn, max_rounds=MAX_ROUNDS, neural_scorer=None, gcn_embeddings=None,
                 strategic_controller=None, mcfp_flows=None, pair_dist_km=None, neural_blend=0.3):
    """
    Multi-round Hungarian algorithm with marginal synergy.
    score_fn(person, incident) -> float (analytic score + utility)
    """
    present = {inc["id"]: set(inc.get("assigned_agencies", [])) for inc in incidents}
    
    open_ = {}
    for inc in incidents:
        tgt = target_team(inc.get("type", "other"), inc.get("severity", "medium"))
        open_[inc["id"]] = open_slots(tgt, inc.get("assigned_agencies", []))
        
    free_personnel = list(personnel)
    matches = []
    
    # Precompute neural scores if available (features shared with training: resqnet/inference/featurize.py).
    neural_scores = None
    if neural_scorer and gcn_embeddings is not None and len(free_personnel) > 0 and len(incidents) > 0:
        from resqnet.inference.featurize import agency_onehot, incident_attr, pair_features

        if pair_dist_km is None:
            pair_dist_km = straight_line_km(free_personnel, incidents)
        inc_attr = torch.tensor([incident_attr(inc, open_[inc["id"]]) for inc in incidents], dtype=torch.float32)
        pf = pair_features(free_personnel, incidents, pair_dist_km, open_, present)
        neural_scores = neural_scorer.preferences(gcn_embeddings, agency_onehot(free_personnel), inc_attr, pf)

    for r in range(max_rounds):
        cols = [inc for inc in incidents if sum(open_[inc["id"]].values()) > 0]
        if not cols or not free_personnel:
            break
            
        S = np.zeros((len(free_personnel), len(cols)), dtype=np.float32)
        for p_idx, p in enumerate(free_personnel):
            for i_idx, inc in enumerate(cols):
                base_score = score_fn(p, inc, present[inc["id"]]) # base_score handles utility
                S[p_idx, i_idx] = base_score
                
        if neural_scores is not None:
            # Map free_personnel/cols back to original indices to extract neural term
            orig_p_indices = [personnel.index(p) for p in free_personnel]
            orig_i_indices = [incidents.index(inc) for inc in cols]
            
            for p_i, o_p in enumerate(orig_p_indices):
                for c_i, o_i in enumerate(orig_i_indices):
                    n_term = neural_scores[o_p, o_i]
                    # Blend
                    max_s = max(1.0, float(S.max()))
                    S[p_i, c_i] = (1 - neural_blend) * S[p_i, c_i] + neural_blend * max_s * n_term
                    
        # Apply slot and synergy modifiers
        marginal_synergy_matrix = np.ones_like(S)
        neural_terms_recorded = np.zeros_like(S) # for logging
        for p_idx, p in enumerate(free_personnel):
            for i_idx, inc in enumerate(cols):
                agency = p.get("agency", 2)
                if open_[inc["id"]].get(agency, 0) == 0:
                    S[p_idx, i_idx] *= SLOT_MISMATCH_FACTOR
                else:
                    ms = marginal_synergy(frozenset(present[inc["id"]]), agency)
                    marginal_synergy_matrix[p_idx, i_idx] = ms
                    S[p_idx, i_idx] *= ms
                    
                if neural_scores is not None:
                    o_p = personnel.index(p)
                    o_i = incidents.index(inc)
                    neural_terms_recorded[p_idx, i_idx] = neural_scores[o_p, o_i]
                    
        if strategic_controller is not None and mcfp_flows is not None:
            # Requires full integration, simplifying for now
            pass
            
        row_ind, col_ind = linear_sum_assignment(-S)
        
        # Commit matches
        matched_this_round = []
        for ri, ci in zip(row_ind, col_ind):
            if S[ri, ci] > 0:
                p = free_personnel[ri]
                inc = cols[ci]
                agency = p.get("agency", 2)
                
                # Update state
                present[inc["id"]].add(agency)
                open_[inc["id"]][agency] = max(0, open_[inc["id"]].get(agency, 0) - 1)
                
                n_term = neural_terms_recorded[ri, ci] if neural_scores is not None else 0.0
                matches.append({
                    "round": r + 1,
                    "personnel": p,
                    "incident": inc,
                    "score": float(S[ri, ci]),
                    "marginal_synergy": float(marginal_synergy_matrix[ri, ci]),
                    "neural_term": float(n_term)
                })
                matched_this_round.append(p)
                
        # Remove assigned personnel
        for p in matched_this_round:
            free_personnel.remove(p)
            
    return matches
