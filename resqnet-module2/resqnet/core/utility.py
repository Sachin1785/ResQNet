import math
import torch

# Pre-registered agency speeds (m/s) from specification Section IV
# 0: Law Enforcement / Police (16.5 m/s = 59.4 km/h)
# 1: Fire Rescue (11.0 m/s = 39.6 km/h)
# 2: Medical / Ambulance (14.0 m/s = 50.4 km/h)
AGENCY_SPEEDS_MPS = {
    0: 16.5,
    1: 11.0,
    2: 14.0
}

# Pre-registered transit decay constant: 5% loss per minute of delay
DEFAULT_LAMBDA_PER_MIN = 0.0513  # -math.log(0.95)

def compute_transit_times_minutes(
    distance_matrix_km: torch.Tensor,
    category_labels: torch.Tensor
) -> torch.Tensor:
    """
    Computes transit time in minutes for each (incident, unit) pair.
    distance_matrix_km: (N_zones, M_resources)
    category_labels: (M_resources,)
    Returns: (N_zones, M_resources) in minutes
    """
    device = distance_matrix_km.device
    speeds = torch.tensor(
        [AGENCY_SPEEDS_MPS.get(int(c.item()), 14.0) for c in category_labels],
        dtype=torch.float32,
        device=device
    ) # (M,) in m/s
    
    # distance in meters / speed in m/s -> seconds -> minutes
    transit_seconds = (distance_matrix_km * 1000.0) / speeds.unsqueeze(0)
    return transit_seconds / 60.0

def compute_survival_probabilities(
    allocation_matrix: torch.Tensor,
    distance_matrix_km: torch.Tensor,
    category_labels: torch.Tensor,
    lambda_decay: float = DEFAULT_LAMBDA_PER_MIN,
    viability_threshold: float = 0.5
) -> torch.Tensor:
    """
    Calculates per-incident survival probability P_surv in (0, 1].
    For zones with allocated units, survival probability decays exponentially
    with the mean transit time of allocated units.
    """
    N, M = allocation_matrix.shape
    device = allocation_matrix.device
    
    t_min = compute_transit_times_minutes(distance_matrix_km, category_labels) # (N, M)
    is_allocated = allocation_matrix >= viability_threshold # (N, M)
    
    # Calculate weighted / mean transit time for assigned units per incident
    alloc_sum = torch.sum(allocation_matrix * is_allocated.float(), dim=1) # (N,)
    has_units = alloc_sum > 1e-6
    
    time_sum = torch.sum(t_min * allocation_matrix * is_allocated.float(), dim=1) # (N,)
    avg_transit_time = torch.zeros(N, device=device)
    avg_transit_time[has_units] = time_sum[has_units] / alloc_sum[has_units]
    
    # P_surv = exp(-lambda * transit_time)
    p_surv = torch.exp(-lambda_decay * avg_transit_time)
    return p_surv

def calculate_utility(
    allocation_matrix: torch.Tensor,
    effectiveness_matrix: torch.Tensor,
    category_labels: torch.Tensor,
    viability_threshold: float = 0.5,
    sigmoid_k: float = 5.0,
    alpha: float = 0.6,
    survival_prob: torch.Tensor = None,
    distance_matrix_km: torch.Tensor = None,
    lambda_decay: float = DEFAULT_LAMBDA_PER_MIN,
    max_demand: torch.Tensor = None
) -> torch.Tensor:
    """
    allocation_matrix: (N_zones, M_resources)
    effectiveness_matrix: (N_zones, M_resources)
    category_labels: (M_resources,) containing integers 0, 1, 2 (Agencies: Law Enforcement, Fire Rescue, Medical)
    survival_prob: (N_zones,) - if None and distance_matrix_km provided, computed via transit decay
    distance_matrix_km: (N_zones, M_resources) in km
    lambda_decay: decay per minute (default 0.0513)
    max_demand: (N_zones,)
    """
    N = allocation_matrix.shape[0]
    device = allocation_matrix.device
    
    if survival_prob is None:
        if distance_matrix_km is not None:
            survival_prob = compute_survival_probabilities(
                allocation_matrix,
                distance_matrix_km,
                category_labels,
                lambda_decay=lambda_decay,
                viability_threshold=viability_threshold
            )
        else:
            survival_prob = torch.ones(N, device=device)
            
    if max_demand is None:
        max_demand = torch.full((N,), float('inf'), device=device)

    # Sigmoid viability threshold
    eff_allocation = allocation_matrix * (1.0 / (1.0 + torch.exp(-sigmoid_k * (allocation_matrix - viability_threshold))))
    
    # Base utility
    base_utility = torch.sum(effectiveness_matrix * (eff_allocation ** alpha), dim=1)
    
    # Tiered Synergy
    is_present = allocation_matrix >= viability_threshold
    
    cat_0 = is_present[:, category_labels == 0].any(dim=1)
    cat_1 = is_present[:, category_labels == 1].any(dim=1)
    cat_2 = is_present[:, category_labels == 2].any(dim=1)
    
    num_categories_present = cat_0.int() + cat_1.int() + cat_2.int()
    
    # Use central synergy map
    synergy_map = torch.tensor([1.0, 1.0, 1.10, 1.15], device=device)
    synergy = synergy_map[num_categories_present]
    
    unbounded_utility = base_utility * synergy * survival_prob
    
    return torch.minimum(unbounded_utility, max_demand)

