# Pre-registered scoring weights (sum to 1.0)
W_DIST = 0.50
W_ROLE = 0.30
W_SEV = 0.20

ROLE_BASE_NONMATCH = 0.5
ROLE_TOP = 2.0
ROLE_RANK_DECAY = 0.4

SEVERITY_WEIGHTS = {
    "critical": 3.0,
    "high": 2.0,
    "medium": 1.2,
    "low": 0.8
}

ROLE_AFFINITY = {
    "fire": ["Fire Fighter", "Paramedic", "Police Officer"],
    "medical": ["Paramedic", "Doctor", "Fire Fighter", "Police Officer"],
    "accident": ["Police Officer", "Paramedic", "Fire Fighter"],
    "natural_disaster": ["Fire Fighter", "Police Officer", "Paramedic"],
    "other": ["Police Officer", "Paramedic", "Fire Fighter"],
}

def role_affinity_score(role: str, incident_type: str) -> float:
    """Calculates the affinity score of a role to an incident type in [0.5, 2.0]."""
    affinity_list = ROLE_AFFINITY.get(incident_type, [])
    if role in affinity_list:
        rank = affinity_list.index(role)
        return ROLE_TOP - (rank * ROLE_RANK_DECAY)
    return ROLE_BASE_NONMATCH

def distance_score(dist_km: float) -> float:
    """Calculates the normalized distance score in (0, 1]."""
    return 1.0 / (1.0 + max(0.0, dist_km))

def severity_weight(label: str) -> float:
    """Gets the raw severity weight in [0.8, 3.0]."""
    return SEVERITY_WEIGHTS.get(label, 1.0)

def normalized_analytic_pair_score(dist_km: float, role: str, incident_type: str, severity_label: str) -> float:
    """
    Calculates the normalized analytic pair score.
    Each dimension is rescaled to [0, 1] before linear combination:
      - s_dist: in (0, 1]
      - s_role: (raw_role - 0.5) / 1.5 in [0, 1]
      - s_sev:  (raw_sev - 0.8) / 2.2 in [0, 1]
    Output is strictly bounded in [0, 1].
    """
    s_dist = distance_score(dist_km)
    
    raw_role = role_affinity_score(role, incident_type)
    s_role = (raw_role - ROLE_BASE_NONMATCH) / (ROLE_TOP - ROLE_BASE_NONMATCH)
    s_role = max(0.0, min(1.0, s_role))
    
    raw_sev = severity_weight(severity_label)
    s_sev = (raw_sev - 0.8) / (3.0 - 0.8)
    s_sev = max(0.0, min(1.0, s_sev))
    
    return W_DIST * s_dist + W_ROLE * s_role + W_SEV * s_sev

def analytic_pair_score(dist_km: float, role: str, incident_type: str, severity_label: str) -> float:
    """Backward-compatible alias pointing to normalized scoring."""
    return normalized_analytic_pair_score(dist_km, role, incident_type, severity_label)

