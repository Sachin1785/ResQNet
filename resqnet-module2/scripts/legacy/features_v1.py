"""Feature builders used by the v1 pre-registered benchmark (frozen).

Moved here from resqnet/core/features.py during the merge. They match the layout the
v1 scorer (weights/legacy-v1/resqnet_scorer.pt, trained by train_v1.py) was trained on.
New code must use resqnet/inference/featurize.py, the builder shared by train.py and dispatch.
"""
import torch

from resqnet.core.features import DEMAND_NORM, DIST_NORM_KM, GCN_IN_CHANNELS, NODE_RAW_DIM, PAIR_DIM


def build_incident_features(incidents) -> torch.Tensor:
    """
    Builds incident attribute tensor of shape [I, NODE_RAW_DIM (7)].
    [severity_norm, demand_ratio, onehot(5 incident types)]
    """
    type_to_idx = {"fire": 0, "medical": 1, "accident": 2, "disaster": 3, "other": 4}
    feats = []
    for inc in incidents:
        sev_norm = float(inc.get("severity_idx", 3)) / 5.0
        # demand ratio
        demand_ratio = min(1.0, float(inc.get("severity_idx", 3) * 2.0) / DEMAND_NORM)
        t_onehot = [0.0] * 5
        t_idx = type_to_idx.get(inc.get("type", "other"), 4)
        t_onehot[t_idx] = 1.0
        feats.append([sev_norm, demand_ratio] + t_onehot)
    if not feats:
        return torch.zeros((0, NODE_RAW_DIM), dtype=torch.float32)
    return torch.tensor(feats, dtype=torch.float32)

def build_graph_node_features(graph, incidents, units) -> torch.Tensor:
    """
    Builds node feature matrix of shape [N_nodes, GCN_IN_CHANNELS (8)].
    [severity_norm, demand_ratio, onehot(5), is_incident_or_unit]
    """
    node_list = list(graph.nodes())
    node_to_idx = {n: i for i, n in enumerate(node_list)}
    X = torch.zeros((len(node_list), GCN_IN_CHANNELS), dtype=torch.float32)
    
    type_to_idx = {"fire": 0, "medical": 1, "accident": 2, "disaster": 3, "other": 4}
    for inc in incidents:
        if inc["node"] in node_to_idx:
            idx = node_to_idx[inc["node"]]
            X[idx, 0] = float(inc.get("severity_idx", 3)) / 5.0
            X[idx, 1] = min(1.0, float(inc.get("severity_idx", 3) * 2.0) / DEMAND_NORM)
            t_idx = type_to_idx.get(inc.get("type", "other"), 4)
            X[idx, 2 + t_idx] = 1.0
            X[idx, 7] = 1.0 # online/active incident flag
            
    for u in units:
        if u["node"] in node_to_idx:
            idx = node_to_idx[u["node"]]
            X[idx, 7] = max(X[idx, 7].item(), 0.5) # unit presence
            
    return X, node_to_idx

def build_pair_features(units, incidents, dist_matrix_km) -> torch.Tensor:
    """
    Builds pairwise feature tensor of shape [1, U, I, PAIR_DIM (11)].
    Features per (u, i):
      [0]: normalized distance score = 1 / (1 + d_km)
      [1]: raw distance scaled = min(1.0, d_km / 20.0)
      [2:5]: agency one-hot (3)
      [5:10]: incident type one-hot (5)
      [10]: severity normalized (1)
    """
    U = len(units)
    I = len(incidents)
    pair_feats = torch.zeros((1, U, I, PAIR_DIM), dtype=torch.float32)
    
    type_to_idx = {"fire": 0, "medical": 1, "accident": 2, "disaster": 3, "other": 4}
    
    for u_idx, u in enumerate(units):
        agency = u.get("agency", 0)
        agency_onehot = [1.0 if a == agency else 0.0 for a in range(3)]
        
        for i_idx, inc in enumerate(incidents):
            d_km = float(dist_matrix_km[u_idx, i_idx])
            s_dist = 1.0 / (1.0 + max(0.0, d_km))
            d_scaled = min(1.0, max(0.0, d_km) / DIST_NORM_KM)
            
            t_onehot = [0.0] * 5
            t_idx = type_to_idx.get(inc.get("type", "other"), 4)
            t_onehot[t_idx] = 1.0
            
            sev_norm = float(inc.get("severity_idx", 3)) / 5.0
            
            vec = [s_dist, d_scaled] + agency_onehot + t_onehot + [sev_norm]
            pair_feats[0, u_idx, i_idx] = torch.tensor(vec, dtype=torch.float32)
            
    return pair_feats

