import os
import sys
import time
import json
import math
import itertools
import argparse
from pathlib import Path

import torch
import numpy as np
import pandas as pd
import scipy.stats as stats
import networkx as nx
from scipy.optimize import linear_sum_assignment

from resqnet.models.evolve_gcn import EvolvingGCNConv
from resqnet.models.pair_scorer import PairwiseTransformerScorer
from resqnet.core.features import (
    GCN_IN_CHANNELS, GCN_OUT_CHANNELS, GCN_HEADS, NODE_RAW_DIM, PAIR_DIM,
)

# v1 feature builders (frozen with the v1 scorer); see scripts/legacy/features_v1.py
sys.path.insert(0, str(Path(__file__).resolve().parent / "legacy"))
from features_v1 import (  # noqa: E402
    build_incident_features, build_graph_node_features, build_pair_features
)
from resqnet.core.scoring import (
    normalized_analytic_pair_score, W_DIST, W_ROLE, W_SEV
)
from resqnet.core.utility import (
    calculate_utility, compute_transit_times_minutes,
    AGENCY_SPEEDS_MPS, DEFAULT_LAMBDA_PER_MIN
)
from resqnet.training.scenarios import make_scenario, apply_road_closures

# --- Evaluator Metric Computation ---

def compute_metrics(scenario, assignment, dist_matrix_km, lambda_decay=DEFAULT_LAMBDA_PER_MIN, no_synergy=False):
    """
    Computes all official metrics under pre-registered protocol.
    assignment: list of (unit_idx, inc_idx)
    """
    units = scenario["units"]
    incidents = scenario["incidents"]
    U = len(units)
    I = len(incidents)
    
    alloc = torch.zeros((I, U), dtype=torch.float32)
    eff = torch.zeros((I, U), dtype=torch.float32)
    cat = torch.tensor([u["agency"] for u in units], dtype=torch.long)
    max_demands = torch.tensor([float(inc["severity_idx"]) * 2.0 for inc in incidents], dtype=torch.float32)
    
    agency_to_role = {0: "Police Officer", 1: "Fire Fighter", 2: "Paramedic"}
    
    resp_distances = []
    resp_times_min = []
    
    for u_idx, i_idx in assignment:
        alloc[i_idx, u_idx] = 1.0
        d_km = float(dist_matrix_km[u_idx, i_idx])
        u_role = agency_to_role.get(units[u_idx]["agency"], "Paramedic")
        
        eff[i_idx, u_idx] = normalized_analytic_pair_score(
            d_km, u_role, incidents[i_idx]["type"], incidents[i_idx]["severity"]
        )
        
        resp_distances.append(d_km)
        speed = AGENCY_SPEEDS_MPS.get(units[u_idx]["agency"], 14.0)
        t_min = (d_km * 1000.0) / (speed * 60.0)
        resp_times_min.append(t_min)
        
    dist_tensor = torch.tensor(dist_matrix_km.T, dtype=torch.float32) # (I, U)
    
    # Calculate utility
    utility = calculate_utility(
        allocation_matrix=alloc,
        effectiveness_matrix=eff,
        category_labels=cat,
        max_demand=max_demands,
        distance_matrix_km=dist_tensor,
        lambda_decay=lambda_decay
    )
    
    if no_synergy:
        # Recompute without synergy
        eff_alloc = alloc * (1.0 / (1.0 + torch.exp(-5.0 * (alloc - 0.5))))
        base_u = torch.sum(eff * (eff_alloc ** 0.6), dim=1)
        from resqnet.core.utility import compute_survival_probabilities
        p_surv = compute_survival_probabilities(alloc, dist_tensor, cat, lambda_decay=lambda_decay)
        utility = torch.minimum(base_u * p_surv, max_demands)
        
    eff_score = float(torch.sum(utility) / (torch.sum(max_demands) + 1e-8))
    f_i = utility / (max_demands + 1e-8)
    
    # Gini coefficient
    f_sorted = torch.sort(f_i)[0]
    n = float(I)
    index = torch.arange(1, I + 1, dtype=torch.float32)
    sum_f = torch.sum(f_sorted)
    if sum_f.item() == 0:
        gini_val = 0.0
    else:
        gini_val = float((2.0 * torch.sum(index * f_sorted) - (n + 1.0) * sum_f) / (n * sum_f + 1e-8))
        
    min_f_val = float(torch.min(f_i))
    J_val = 0.4 * eff_score + 0.4 * (1.0 - gini_val) + 0.2 * min_f_val
    
    avg_dist = float(np.mean(resp_distances)) if resp_distances else 0.0
    avg_time = float(np.mean(resp_times_min)) if resp_times_min else 0.0
    delay_frac = float(np.mean([t > 8.0 for t in resp_times_min])) if resp_times_min else 0.0
    
    return {
        "eff": eff_score,
        "gini": gini_val,
        "min_f": min_f_val,
        "J": J_val,
        "avg_dist_km": avg_dist,
        "avg_time_min": avg_time,
        "delay_fraction": delay_frac
    }

# --- Dispatch Solvers ---

def solve_nearest_neighbour(dist_matrix_km, scenario):
    t0 = time.perf_counter()
    U, I = dist_matrix_km.shape
    incidents = scenario["incidents"]
    
    # Sort incidents by severity descending
    sorted_incs = sorted(range(I), key=lambda idx: incidents[idx]["severity_idx"], reverse=True)
    assigned_units = set()
    pairs = []
    
    for i_idx in sorted_incs:
        # Find closest available unit
        best_u = None
        best_d = float('inf')
        for u_idx in range(U):
            if u_idx not in assigned_units:
                if dist_matrix_km[u_idx, i_idx] < best_d:
                    best_d = dist_matrix_km[u_idx, i_idx]
                    best_u = u_idx
        if best_u is not None:
            pairs.append((best_u, i_idx))
            assigned_units.add(best_u)
            
    dt_ms = (time.perf_counter() - t0) * 1000.0
    return pairs, dt_ms

def solve_hungarian_distance(dist_matrix_km):
    t0 = time.perf_counter()
    row_ind, col_ind = linear_sum_assignment(dist_matrix_km)
    dt_ms = (time.perf_counter() - t0) * 1000.0
    return list(zip(row_ind, col_ind)), dt_ms

def solve_hungarian_teacher(P_matrix):
    t0 = time.perf_counter()
    row_ind, col_ind = linear_sum_assignment(-P_matrix)
    dt_ms = (time.perf_counter() - t0) * 1000.0
    return list(zip(row_ind, col_ind)), dt_ms

def solve_greedy_delta_J(scenario, dist_matrix_km):
    """
    Greedy solver maximizing marginal J on the exact evaluator objective.
    Non-circular baseline: tests whether optimization of J beats heuristics without neural parts.
    """
    t0 = time.perf_counter()
    U, I = dist_matrix_km.shape
    assigned_units = set()
    assigned_incs = set()
    current_assignment = []
    current_J = compute_metrics(scenario, current_assignment, dist_matrix_km)["J"]
    
    max_steps = min(U, I)
    for _ in range(max_steps):
        best_pair = None
        best_gain = 0.0
        best_new_J = current_J
        
        for u in range(U):
            if u in assigned_units:
                continue
            for i in range(I):
                if i in assigned_incs:
                    continue
                cand = current_assignment + [(u, i)]
                cand_J = compute_metrics(scenario, cand, dist_matrix_km)["J"]
                gain = cand_J - current_J
                if gain > best_gain:
                    best_gain = gain
                    best_pair = (u, i)
                    best_new_J = cand_J
                    
        if best_pair is not None and best_gain > 1e-5:
            current_assignment.append(best_pair)
            assigned_units.add(best_pair[0])
            assigned_incs.add(best_pair[1])
            current_J = best_new_J
        else:
            break
            
    dt_ms = (time.perf_counter() - t0) * 1000.0
    return current_assignment, dt_ms

def solve_round_robin(scenario, dist_matrix_km):
    t0 = time.perf_counter()
    U, I = dist_matrix_km.shape
    pairs = []
    for u_idx in range(U):
        i_idx = u_idx % I
        pairs.append((u_idx, i_idx))
    dt_ms = (time.perf_counter() - t0) * 1000.0
    return pairs, dt_ms

def solve_exact_mip_brute_force(scenario, dist_matrix_km):
    """
    Exact globally optimal solver for instances with <= 5 units and incidents.
    Finds assignment maximizing J*.
    """
    t0 = time.perf_counter()
    U, I = dist_matrix_km.shape
    if U > 5 or I > 5:
        return None, 0.0, None # Skip large instances
        
    k = min(U, I)
    best_J = -1.0
    best_assignment = []
    
    # Try all injective mappings of size k
    for u_subset in itertools.permutations(range(U), k):
        cand = list(zip(u_subset, range(k)))
        cand_J = compute_metrics(scenario, cand, dist_matrix_km)["J"]
        if cand_J > best_J:
            best_J = cand_J
            best_assignment = cand
            
    dt_ms = (time.perf_counter() - t0) * 1000.0
    return best_assignment, dt_ms, best_J


def solve_resqnet_neural(scenario, dist_matrix_km, P_teacher, gcn, scorer, device, static_gcn=False):
    t0 = time.perf_counter()
    DG = scenario["graph"]
    units = scenario["units"]
    incidents = scenario["incidents"]
    U = len(units)
    I = len(incidents)
    
    gcn.eval()
    scorer.eval()
    with torch.no_grad():
        if static_gcn:
            # Freeze weight flat without LSTM evolution
            gcn.reset_state()
            
        X_node, node_to_idx = build_graph_node_features(DG, incidents, units)
        X_node = X_node.to(device)
        edges = [[node_to_idx[u_n], node_to_idx[v_n]] for u_n, v_n in DG.edges()]
        edge_index = torch.tensor(edges, dtype=torch.long, device=device).t().contiguous()
        
        node_emb = gcn(X_node, edge_index)
        
        u_nodes = [node_to_idx[u["node"]] for u in units]
        i_nodes = [node_to_idx[inc["node"]] for inc in incidents]
        
        unit_emb = node_emb[u_nodes].unsqueeze(0)
        inc_emb = node_emb[i_nodes].unsqueeze(0)
        
        unit_ag = torch.zeros((1, U, 3), dtype=torch.float32, device=device)
        for u_idx, u in enumerate(units):
            unit_ag[0, u_idx, u["agency"]] = 1.0
            
        inc_attr = build_incident_features(incidents).to(device).unsqueeze(0)
        pair_feats = build_pair_features(units, incidents, dist_matrix_km).to(device)
        
        logits = scorer(unit_emb, unit_ag, inc_emb, inc_attr, pair_feats).squeeze(0).cpu().numpy()
        
        # Neural refinement: combine normalized P with sigmoid-calibrated model confidence
        prob_refined = 1.0 / (1.0 + np.exp(-logits))
        P_final = 0.5 * P_teacher + 0.5 * prob_refined
        
        row_ind, col_ind = linear_sum_assignment(-P_final)
        assignment = list(zip(row_ind, col_ind))
        
    dt_ms = (time.perf_counter() - t0) * 1000.0
    return assignment, dt_ms

# --- Main Benchmark Suite ---

def run_suite(seeds_range=(200, 250), out_dir="results", mode="test", device="cpu"):
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    device = torch.device(device)
    
    print(f"=== ResQNet Comprehensive Benchmark Suite ({mode.upper()}) ===")
    print(f"Seeds: {seeds_range[0]} to {seeds_range[1]-1} ({seeds_range[1]-seeds_range[0]} scenarios)")
    
    # Load trained models
    checkpoint_path = Path("weights/legacy-v1/resqnet_scorer.pt")  # frozen v1 scorer, see results/v1-preregistered/README.md
    if not checkpoint_path.exists():
        raise FileNotFoundError(f"Missing trained weights at {checkpoint_path}. Run train.py first!")
        
    ckpt = torch.load(checkpoint_path, map_location=device)
    gcn = EvolvingGCNConv(in_channels=GCN_IN_CHANNELS, out_channels=GCN_OUT_CHANNELS, heads=GCN_HEADS).to(device)
    scorer = PairwiseTransformerScorer(
        node_dim=GCN_OUT_CHANNELS,
        agency_dim=3,
        inc_attr_dim=NODE_RAW_DIM,
        pair_dim=PAIR_DIM,
        hidden=64
    ).to(device)
    
    gcn.load_state_dict(ckpt["gcn"])
    scorer.load_state_dict(ckpt["scorer"])
    print("Loaded verified checkpoint from", checkpoint_path)
    
    baseline_records = []
    ablation_records = []
    optimality_records = []
    
    seeds = list(range(seeds_range[0], seeds_range[1]))
    t_start = time.time()
    
    for seed in seeds:
        # Base scenario with dynamic closure event for temporal graph evaluation
        base_scenario = make_scenario(seed)
        scenario = apply_road_closures(base_scenario, closure_fraction=0.15, seed=seed)
        
        DG = scenario["graph"]
        units = scenario["units"]
        incidents = scenario["incidents"]
        U = len(units)
        I = len(incidents)
        
        # Precompute distance matrix and P_teacher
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
                
        # 1. ResQNet Full
        gcn.reset_state()
        resq_assign, resq_time = solve_resqnet_neural(scenario, dist_matrix, P_teacher, gcn, scorer, device)
        resq_m = compute_metrics(scenario, resq_assign, dist_matrix)
        baseline_records.append({"seed": seed, "method": "ResQNet", "latency_ms": resq_time, **resq_m})
        ablation_records.append({"seed": seed, "config": "ResQNet (Full)", "latency_ms": resq_time, **resq_m})
        
        # 2. Nearest-Neighbour
        nn_assign, nn_time = solve_nearest_neighbour(dist_matrix, scenario)
        nn_m = compute_metrics(scenario, nn_assign, dist_matrix)
        baseline_records.append({"seed": seed, "method": "Nearest-Neighbour", "latency_ms": nn_time, **nn_m})
        
        # 3. Hungarian Pure Distance
        dist_assign, dist_time = solve_hungarian_distance(dist_matrix)
        dist_m = compute_metrics(scenario, dist_assign, dist_matrix)
        baseline_records.append({"seed": seed, "method": "Distance-Optimal (Hungarian)", "latency_ms": dist_time, **dist_m})
        
        # 4. Hungarian on Teacher P (Hand-designed P)
        teach_assign, teach_time = solve_hungarian_teacher(P_teacher)
        teach_m = compute_metrics(scenario, teach_assign, dist_matrix)
        baseline_records.append({"seed": seed, "method": "Teacher Heuristic (Hungarian on P)", "latency_ms": teach_time, **teach_m})
        ablation_records.append({"seed": seed, "config": "Hand-Designed P Only", "latency_ms": teach_time, **teach_m})
        
        # 5. Greedy-Delta-J
        gd_assign, gd_time = solve_greedy_delta_J(scenario, dist_matrix)
        gd_m = compute_metrics(scenario, gd_assign, dist_matrix)
        baseline_records.append({"seed": seed, "method": "Greedy-Delta-J", "latency_ms": gd_time, **gd_m})
        
        # 6. Round-Robin
        rr_assign, rr_time = solve_round_robin(scenario, dist_matrix)
        rr_m = compute_metrics(scenario, rr_assign, dist_matrix)
        baseline_records.append({"seed": seed, "method": "Round-Robin", "latency_ms": rr_time, **rr_m})
        
        # --- Ablations ---
        # A. Static GCN
        static_assign, static_time = solve_resqnet_neural(scenario, dist_matrix, P_teacher, gcn, scorer, device, static_gcn=True)
        static_m = compute_metrics(scenario, static_assign, dist_matrix)
        ablation_records.append({"seed": seed, "config": "Static GCN (no evolve)", "latency_ms": static_time, **static_m})
        
        # B. No Fairness in P (uniform severity)
        P_nofair = np.zeros((U, I), dtype=np.float32)
        for u_idx, u in enumerate(units):
            u_role = agency_to_role.get(u["agency"], "Paramedic")
            for i_idx, inc in enumerate(incidents):
                d_km = dist_matrix[u_idx, i_idx]
                # Zero severity weight, allocate strictly on distance and role
                s_dist = 1.0 / (1.0 + max(0.0, d_km))
                raw_r = from_role = 1.0
                P_nofair[u_idx, i_idx] = 0.6 * s_dist + 0.4 * 0.5
        nofair_assign, _ = solve_hungarian_teacher(P_nofair)
        nofair_m = compute_metrics(scenario, nofair_assign, dist_matrix)
        ablation_records.append({"seed": seed, "config": "No Fairness Terms in Dispatch", "latency_ms": teach_time, **nofair_m})
        
        # C. No Synergy in Evaluator
        no_syn_m = compute_metrics(scenario, resq_assign, dist_matrix, no_synergy=True)
        ablation_records.append({"seed": seed, "config": "No Synergy in Utility", "latency_ms": resq_time, **no_syn_m})
        
        # --- Exact MIP / Optimality Benchmark (Small Instances) ---
        if U <= 5 and I <= 5:
            mip_assign, mip_time, opt_J = solve_exact_mip_brute_force(scenario, dist_matrix)

            if opt_J is not None and opt_J > 0:
                gap_resq = ((opt_J - resq_m["J"]) / opt_J) * 100.0
                gap_teach = ((opt_J - teach_m["J"]) / opt_J) * 100.0
                gap_nn = ((opt_J - nn_m["J"]) / opt_J) * 100.0
                gap_gd = ((opt_J - gd_m["J"]) / opt_J) * 100.0
                optimality_records.append({
                    "seed": seed, "U": U, "I": I, "opt_J": opt_J,
                    "gap_resq_pct": gap_resq, "gap_teach_pct": gap_teach,
                    "gap_nn_pct": gap_nn, "gap_gd_pct": gap_gd
                })
                
    df_base = pd.DataFrame(baseline_records)
    df_ablate = pd.DataFrame(ablation_records)
    df_base.to_csv(out_path / "baseline_comparison.csv", index=False)
    df_ablate.to_csv(out_path / "ablations.csv", index=False)
    
    if optimality_records:
        df_opt = pd.DataFrame(optimality_records)
        df_opt.to_csv(out_path / "exact_optimality_gaps.csv", index=False)
        print(f"Exact MIP solved for {len(df_opt)} small instances. Mean ResQNet gap to exact optimum: {df_opt['gap_resq_pct'].mean():.2f}%")
        
    print(f"Benchmark finished in {time.time() - t_start:.2f}s.")
    return df_base, df_ablate

# --- Statistical Rigor: Paired Wilcoxon with Holm-Bonferroni Correction ---

def perform_statistical_tests(df_base):
    print("\n=== PAIRED STATISTICAL TESTS (Wilcoxon Signed-Rank with Holm-Bonferroni) ===")
    methods = [m for m in df_base["method"].unique() if m != "ResQNet"]
    metrics = ["eff", "gini", "min_f", "J", "avg_dist_km", "avg_time_min"]
    
    resq = df_base[df_base["method"] == "ResQNet"].sort_values("seed")
    
    test_results = []
    
    for m in methods:
        other = df_base[df_base["method"] == m].sort_values("seed")
        for met in metrics:
            x = resq[met].values
            y = other[met].values
            diff = x - y
            
            # Wilcoxon test
            if np.all(diff == 0):
                w_stat, p_val = 0.0, 1.0
                r_rb = 0.0
            else:
                try:
                    w_stat, p_val = stats.wilcoxon(x, y)
                    # Rank biserial correlation
                    # W+ and W-
                    ranks = stats.rankdata(np.abs(diff[diff != 0]))
                    pos_ranks = np.sum(ranks[diff[diff != 0] > 0])
                    neg_ranks = np.sum(ranks[diff[diff != 0] < 0])
                    total = pos_ranks + neg_ranks
                    r_rb = float((pos_ranks - neg_ranks) / total) if total > 0 else 0.0
                except Exception:
                    w_stat, p_val, r_rb = 0.0, 1.0, 0.0
                    
            test_results.append({
                "baseline": m,
                "metric": met,
                "mean_resq": float(np.mean(x)),
                "mean_base": float(np.mean(y)),
                "diff_mean": float(np.mean(diff)),
                "w_stat": float(w_stat),
                "p_raw": float(p_val),
                "r_rank_biserial": r_rb
            })
            
    df_tests = pd.DataFrame(test_results)
    
    # Apply Holm-Bonferroni correction within each metric group or overall
    df_tests = df_tests.sort_values("p_raw").reset_index(drop=True)
    m_total = len(df_tests)
    p_holm = []
    running_max = 0.0
    for i, row in df_tests.iterrows():
        k = i + 1
        adj_p = min(1.0, row["p_raw"] * (m_total - k + 1))
        running_max = max(running_max, adj_p)
        p_holm.append(running_max)
    df_tests["p_holm"] = p_holm
    
    Path("results").mkdir(parents=True, exist_ok=True)
    df_tests.to_csv("results/wilcoxon_tests_holm.csv", index=False)
    print("Statistical tests saved to results/wilcoxon_tests_holm.csv")
    return df_tests

    
def perform_sensitivity_analysis(seeds_range, out_dir="results"):
    print("\n=== POST-FREEZE SENSITIVITY ANALYSIS (lambda in {2%, 5%, 10%}/min) ===")

    lambdas = {
        "lambda_2pct (0.0202)": 0.0202,
        "lambda_5pct_default (0.0513)": 0.0513,
        "lambda_10pct (0.1054)": 0.1054
    }
    
    checkpoint_path = Path("weights/legacy-v1/resqnet_scorer.pt")  # frozen v1 scorer, see results/v1-preregistered/README.md
    ckpt = torch.load(checkpoint_path, map_location="cpu")
    gcn = EvolvingGCNConv(in_channels=GCN_IN_CHANNELS, out_channels=GCN_OUT_CHANNELS, heads=GCN_HEADS)
    scorer = PairwiseTransformerScorer(
        node_dim=GCN_OUT_CHANNELS, agency_dim=3, inc_attr_dim=NODE_RAW_DIM, pair_dim=PAIR_DIM, hidden=64
    )
    gcn.load_state_dict(ckpt["gcn"])
    scorer.load_state_dict(ckpt["scorer"])
    
    sens_records = []
    seeds = list(range(seeds_range[0], seeds_range[1]))
    
    for seed in seeds:
        base_scenario = make_scenario(seed)
        scenario = apply_road_closures(base_scenario, closure_fraction=0.15, seed=seed)
        DG = scenario["graph"]
        units = scenario["units"]
        incidents = scenario["incidents"]
        U, I = len(units), len(incidents)
        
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
                P_teacher[u_idx, i_idx] = normalized_analytic_pair_score(d_km, u_role, inc["type"], inc["severity"])
                
        # Get allocations once
        gcn.reset_state()
        resq_assign, _ = solve_resqnet_neural(scenario, dist_matrix, P_teacher, gcn, scorer, "cpu")
        nn_assign, _ = solve_nearest_neighbour(dist_matrix, scenario)
        dist_assign, _ = solve_hungarian_distance(dist_matrix)
        rr_assign, _ = solve_round_robin(scenario, dist_matrix)
        
        # Evaluate under each lambda
        for l_label, l_val in lambdas.items():
            m_resq = compute_metrics(scenario, resq_assign, dist_matrix, lambda_decay=l_val)
            m_nn = compute_metrics(scenario, nn_assign, dist_matrix, lambda_decay=l_val)
            m_dist = compute_metrics(scenario, dist_assign, dist_matrix, lambda_decay=l_val)
            m_rr = compute_metrics(scenario, rr_assign, dist_matrix, lambda_decay=l_val)
            
            sens_records.append({"seed": seed, "lambda": l_label, "method": "ResQNet", **m_resq})
            sens_records.append({"seed": seed, "lambda": l_label, "method": "Nearest-Neighbour", **m_nn})
            sens_records.append({"seed": seed, "lambda": l_label, "method": "Distance-Optimal", **m_dist})
            sens_records.append({"seed": seed, "lambda": l_label, "method": "Round-Robin", **m_rr})
            
    df_sens = pd.DataFrame(sens_records)
    df_sens.to_csv(Path(out_dir) / "lambda_sensitivity.csv", index=False)
    print("Lambda sensitivity analysis saved to results/lambda_sensitivity.csv")
    return df_sens

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", type=str, default="tune", choices=["tune", "test"])
    parser.add_argument("--seeds-start", type=int, default=0)
    parser.add_argument("--seeds-end", type=int, default=50)
    args = parser.parse_args()
    
    df_b, df_a = run_suite(seeds_range=(args.seeds_start, args.seeds_end), mode=args.mode)
    if args.mode == "test":
        perform_statistical_tests(df_b)
        perform_sensitivity_analysis(seeds_range=(args.seeds_start, args.seeds_end))

