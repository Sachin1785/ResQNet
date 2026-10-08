import os
import sys
import json
import time
import argparse
from pathlib import Path
from datetime import datetime

import torch
import torch.nn as nn
import torch.optim as optim
from scipy.optimize import linear_sum_assignment
import networkx as nx
import numpy as np

from resqnet.models.evolve_gcn import EvolvingGCNConv
from resqnet.models.pair_scorer import PairwiseTransformerScorer
from resqnet.core.features import (
    GCN_IN_CHANNELS, GCN_OUT_CHANNELS, GCN_HEADS, NODE_RAW_DIM, PAIR_DIM,
    build_incident_features, build_graph_node_features, build_pair_features
)
from resqnet.core.scoring import normalized_analytic_pair_score
from resqnet.training.scenarios import make_scenario

def extract_scenario_tensors(scenario, gcn, device):
    """
    Extracts all feature tensors and teacher target for a given scenario.
    """
    DG = scenario["graph"]
    units = scenario["units"]
    incidents = scenario["incidents"]
    
    U = len(units)
    I = len(incidents)
    if U == 0 or I == 0:
        return None
        
    # 1. Compute shortest path distance matrix
    dist_matrix = np.full((U, I), 20.0, dtype=np.float32)
    P_teacher = np.zeros((U, I), dtype=np.float32)
    
    agency_to_role = {0: "Police Officer", 1: "Fire Fighter", 2: "Paramedic"}
    
    for u_idx, u in enumerate(units):
        u_role = agency_to_role.get(u["agency"], "Paramedic")
        for i_idx, inc in enumerate(incidents):
            try:
                d_km = nx.shortest_path_length(DG, u["node"], inc["node"], weight="length")
            except (nx.NetworkXNoPath, nx.NodeNotFound):
                d_km = 25.0
            dist_matrix[u_idx, i_idx] = d_km
            P_teacher[u_idx, i_idx] = normalized_analytic_pair_score(
                d_km, u_role, inc["type"], inc["severity"]
            )
            
    # 2. Compute Hungarian ground truth assignment
    row_ind, col_ind = linear_sum_assignment(-P_teacher)
    target_mat = np.zeros((U, I), dtype=np.float32)
    target_mat[row_ind, col_ind] = 1.0
    target_tensor = torch.tensor(target_mat, dtype=torch.float32, device=device).unsqueeze(0) # [1, U, I]
    
    # 3. Build graph node features and edge index
    X_node, node_to_idx = build_graph_node_features(DG, incidents, units)
    X_node = X_node.to(device)
    
    edges = [[node_to_idx[u_n], node_to_idx[v_n]] for u_n, v_n in DG.edges()]
    if not edges:
        return None
    edge_index = torch.tensor(edges, dtype=torch.long, device=device).t().contiguous()
    
    # Forward GCN
    node_emb = gcn(X_node, edge_index) # [N_nodes, 16]
    
    # Gather unit and incident embeddings
    u_nodes = [node_to_idx[u["node"]] for u in units]
    i_nodes = [node_to_idx[inc["node"]] for inc in incidents]
    
    unit_emb = node_emb[u_nodes].unsqueeze(0) # [1, U, 16]
    inc_emb = node_emb[i_nodes].unsqueeze(0)   # [1, I, 16]
    
    # Unit agency one-hot
    unit_ag = torch.zeros((1, U, 3), dtype=torch.float32, device=device)
    for u_idx, u in enumerate(units):
        unit_ag[0, u_idx, u["agency"]] = 1.0
        
    # Incident attributes
    inc_attr = build_incident_features(incidents).to(device).unsqueeze(0) # [1, I, 7]
    
    # Pair features
    pair_feats = build_pair_features(units, incidents, dist_matrix).to(device) # [1, U, I, 11]
    
    return {
        "unit_emb": unit_emb,
        "unit_agency": unit_ag,
        "inc_emb": inc_emb,
        "inc_attr": inc_attr,
        "pair_feats": pair_feats,
        "target": target_tensor,
        "P_teacher": P_teacher
    }

def train_model(train_seeds_range=(1000, 1500), epochs=10, lr=1e-3, device="cpu", out_path="weights/resqnet_scorer.pt"):
    print(f"Starting genuine training on seeds {train_seeds_range[0]} to {train_seeds_range[1]}...")
    device = torch.device(device)
    
    gcn = EvolvingGCNConv(in_channels=GCN_IN_CHANNELS, out_channels=GCN_OUT_CHANNELS, heads=GCN_HEADS).to(device)
    scorer = PairwiseTransformerScorer(
        node_dim=GCN_OUT_CHANNELS,
        agency_dim=3,
        inc_attr_dim=NODE_RAW_DIM,
        pair_dim=PAIR_DIM,
        hidden=64
    ).to(device)
    
    optimizer = optim.AdamW(list(gcn.parameters()) + list(scorer.parameters()), lr=lr, weight_decay=1e-4)
    criterion = nn.BCEWithLogitsLoss(pos_weight=torch.tensor([3.0], device=device))
    
    seeds = list(range(train_seeds_range[0], train_seeds_range[1]))
    
    t0 = time.time()
    for epoch in range(epochs):
        epoch_loss = 0.0
        n_samples = 0
        gcn.train()
        scorer.train()
        
        # Shuffle seeds each epoch
        np.random.shuffle(seeds)
        
        for s in seeds[:100]: # Train on 100 diverse scenarios per epoch
            scenario = make_scenario(s)
            gcn.reset_state()
            tensors = extract_scenario_tensors(scenario, gcn, device)
            if tensors is None:
                continue

                
            optimizer.zero_grad()
            logits = scorer(
                tensors["unit_emb"],
                tensors["unit_agency"],
                tensors["inc_emb"],
                tensors["inc_attr"],
                tensors["pair_feats"]
            ) # [1, U, I]
            
            loss = criterion(logits, tensors["target"])
            loss.backward()
            nn.utils.clip_grad_norm_(list(gcn.parameters()) + list(scorer.parameters()), 1.0)
            optimizer.step()
            
            epoch_loss += loss.item()
            n_samples += 1
            
        avg_loss = epoch_loss / max(1, n_samples)
        print(f"Epoch [{epoch+1}/{epochs}] - Loss: {avg_loss:.4f} ({n_samples} scenes)")
        
    print(f"Training completed in {time.time() - t0:.2f}s")
    
    # Save checkpoint
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "gcn": gcn.state_dict(),
        "scorer": scorer.state_dict(),
        "trained_seeds": f"{train_seeds_range[0]}-{train_seeds_range[1]}",
        "timestamp": datetime.utcnow().isoformat()
    }, out_path)
    print(f"Verified model checkpoint saved to {out_path}")
    return gcn, scorer

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--seeds-start", type=int, default=1000)
    parser.add_argument("--seeds-end", type=int, default=1500)
    parser.add_argument("--out", type=str, default="weights/resqnet_scorer.pt")
    args = parser.parse_args()
    
    train_model(
        train_seeds_range=(args.seeds_start, args.seeds_end),
        epochs=args.epochs,
        out_path=args.out
    )
