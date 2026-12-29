"""Teacher used by train.py: solve_rounds v2 (team slots, marginal synergy, multi-round Hungarian)
on the analytic pair score with a given distance matrix (road km in train.py).

Incident types go through core.scoring.canonical_affinity_key (inside role_affinity_score and
target_team), so a scenario incident of type "disaster" is scored and staffed exactly like
"natural_disaster". Before this, "disaster" got no role affinity and the "other" team table.

teacher_score_fn / teacher_matches import no torch.
"""
import networkx as nx

from resqnet.core.dispatch_rounds import MAX_ROUNDS, solve_rounds
from resqnet.core.features import role_to_agency  # noqa: F401  (kept for older imports)
from resqnet.core.scoring import analytic_pair_score

AGENCY_ROLE = {0: "Police Officer", 1: "Fire Fighter", 2: "Paramedic"}


def _role(unit):
    return unit.get("role") or AGENCY_ROLE[int(unit.get("agency", 2))]


def teacher_score_fn(dist, units, incidents):
    """score_fn for solve_rounds: analytic score with dist[u, i] km (any 2-D indexable: tensor or array).

    units and incidents need unique "id" keys.
    """
    iu = {u["id"]: k for k, u in enumerate(units)}
    ii = {i["id"]: k for k, i in enumerate(incidents)}

    def fn(person, incident, _present):
        d = float(dist[iu[person["id"]], ii[incident["id"]]])
        return analytic_pair_score(d, _role(person), incident["type"], incident["severity"])

    return fn


def teacher_matches(units, incidents, dist, max_rounds=MAX_ROUNDS):
    """The teacher's assignment: solve_rounds v2 with its defaults (slots, synergy, no neural, no MCFP)."""
    return solve_rounds([dict(i) for i in incidents], [dict(u) for u in units], teacher_score_fn(dist, units, incidents),
                        max_rounds=max_rounds, use_slots=True, use_synergy=True, mcfp_guidance=False)


def get_teacher_costs(scenario):
    """
    Pairwise analytic score with road (Dijkstra) distances for a make_scenario() scenario.
    Returns (C [U, I] float tensor, feasibility mask [U, I] bool tensor; False where no path exists).
    This is the single-round score matrix; the teacher's labels come from teacher_matches.
    """
    import torch

    G = scenario["graph"]
    units = scenario["units"]
    incidents = scenario["incidents"]

    C = torch.zeros((len(units), len(incidents)))
    mask = torch.ones((len(units), len(incidents)), dtype=torch.bool)
    for i, u in enumerate(units):
        for j, inc in enumerate(incidents):
            try:
                d_km = nx.shortest_path_length(G, u["node"], inc["node"], weight="length")
            except nx.NetworkXNoPath:
                mask[i, j] = False
                continue
            C[i, j] = analytic_pair_score(d_km, _role(u), inc["type"], inc["severity"])
    return C, mask
