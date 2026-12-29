"""Feature construction shared by training (train.py) and inference (solve_rounds / the worker).

Keeping one implementation guarantees the scorer sees the same features it was trained on.

Graph for the EvolvingGCN: U unit nodes followed by I incident nodes (this order is what
NeuralScorer.preferences expects). Bipartite edges connect each unit to its K nearest incidents
and each incident to its K nearest units, both directions, with edge_attr = distance / DIST_NORM_KM.
The distance matrix is road km in the "road" domain and straight-line km in the "knn" domain.

Node features (NODE_RAW_DIM = 7, + is_online appended by the graph = GCN_IN_CHANNELS = 8):
  incident: [severity_norm, demand_ratio, onehot(5 canonical types)]
  unit:     [-1 (unit marker), 0, onehot(agency, 3), 0, 0]
"""
import torch

from resqnet.core.features import (
    DB_SEVERITY_NORM,
    DB_TYPE_TO_CANON,
    DEMAND_NORM,
    DIST_NORM_KM,
    INCIDENT_TYPES,
    NEED_NORM,
)
from resqnet.core.scoring import ROLE_TOP, canonical_affinity_key, role_affinity_score

K_NEIGHBOURS = 5
AGENCY_ROLE = {0: "Police Officer", 1: "Fire Fighter", 2: "Paramedic"}


def canon_type(t):
    """Canonical feature type (core.features.INCIDENT_TYPES) for any type spelling.

    Goes through core.scoring.canonical_affinity_key, so "disaster", "natural_disaster" and the
    backend aliases ("flood", "earthquake", ...) all get the "disaster" one-hot.
    """
    return DB_TYPE_TO_CANON.get(canonical_affinity_key(t), "other")


def incident_attr(incident, open_slots_for_inc):
    t_idx = INCIDENT_TYPES.index(canon_type(incident.get("type")))
    sev = DB_SEVERITY_NORM.get(str(incident.get("severity", "medium")).lower(), 0.5)
    demand = min(sum(open_slots_for_inc.values()) / DEMAND_NORM, 1.0)
    return [sev, demand] + [1.0 if i == t_idx else 0.0 for i in range(len(INCIDENT_TYPES))]


def unit_attr(unit):
    a = int(unit.get("agency", 2))
    return [-1.0, 0.0] + [1.0 if i == a else 0.0 for i in range(3)] + [0.0, 0.0]


def gcn_inputs(units, incidents, dist_km, open_slots):
    """dist_km: [U, I] tensor. Returns (x [U+I, 8], edge_index [2, E], edge_attr [E, 1])."""
    U, I = len(units), len(incidents)
    feats = [unit_attr(u) for u in units] + [incident_attr(inc, open_slots[inc["id"]]) for inc in incidents]
    x = torch.tensor([f + [1.0] for f in feats], dtype=torch.float32)  # + is_online
    src, dst, attr = [], [], []
    if U and I:
        k_i = min(K_NEIGHBOURS, I)
        k_u = min(K_NEIGHBOURS, U)
        pairs = set()
        for u in range(U):
            for i in torch.topk(-dist_km[u], k_i).indices.tolist():
                pairs.add((u, i))
        for i in range(I):
            for u in torch.topk(-dist_km[:, i], k_u).indices.tolist():
                pairs.add((u, i))
        for u, i in sorted(pairs):
            d = float(dist_km[u, i]) / DIST_NORM_KM
            src += [u, U + i]
            dst += [U + i, u]
            attr += [[d], [d]]
    edge_index = torch.tensor([src, dst], dtype=torch.long) if src else torch.empty((2, 0), dtype=torch.long)
    edge_attr = torch.tensor(attr, dtype=torch.float32) if attr else torch.empty((0, 1))
    return x, edge_index, edge_attr


def pair_features(units, incidents, dist_km, open_slots, present):
    """[U, I, 11]: 1/(1+d), d/20, role affinity, need ratio, severity, agency onehot, agencies present."""
    U, I = len(units), len(incidents)
    pf = torch.zeros((U, I, 11), dtype=torch.float32)
    for ui, u in enumerate(units):
        a = int(u.get("agency", 2))
        role = u.get("role") or AGENCY_ROLE[a]
        for ii, inc in enumerate(incidents):
            d = float(dist_km[ui, ii])
            pf[ui, ii, 0] = 1.0 / (1.0 + d)
            pf[ui, ii, 1] = min(d / DIST_NORM_KM, 1.0)
            pf[ui, ii, 2] = role_affinity_score(role, canonical_affinity_key(inc.get("type", "other"))) / ROLE_TOP
            pf[ui, ii, 3] = min(open_slots[inc["id"]].get(a, 0) / NEED_NORM, 1.0)
            pf[ui, ii, 4] = DB_SEVERITY_NORM.get(str(inc.get("severity", "medium")).lower(), 0.5)
            pf[ui, ii, 5 + a] = 1.0
            for p in present.get(inc["id"], ()):
                pf[ui, ii, 8 + int(p)] = 1.0
    return pf


def agency_onehot(units):
    a = torch.tensor([int(u.get("agency", 2)) for u in units], dtype=torch.long)
    return torch.nn.functional.one_hot(a, num_classes=3).float()


def embeddings(gcn, units, incidents, dist_km, open_slots, device="cpu"):
    x, ei, ea = gcn_inputs(units, incidents, dist_km, open_slots)
    return gcn(x.to(device), ei.to(device), ea.to(device))


def logits(scorer, emb, units, incidents, dist_km, open_slots, present):
    U = len(units)
    inc_attr = torch.tensor([incident_attr(i, open_slots[i["id"]]) for i in incidents], dtype=torch.float32)
    pf = pair_features(units, incidents, dist_km, open_slots, present)
    return scorer(emb[:U].unsqueeze(0), agency_onehot(units).unsqueeze(0), emb[U:].unsqueeze(0),
                  inc_attr.unsqueeze(0), pf.unsqueeze(0)).squeeze(0)
