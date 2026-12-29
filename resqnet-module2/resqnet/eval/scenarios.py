"""Seeded scenario suites with explicit sizes (U units x I incidents) for the v2 allocation experiments.

Built on the ideas of `resqnet.training.scenarios.make_scenario` (random geometric road graph, largest
connected component, both directions, winding factor 1.0-1.4 per road, shortest-path road distances), but
parameterised by size, torch-free and driven only by a local numpy Generator (no global RNG state).

Generation (all documented constants are module-level so they show up in reviews):

* Seed stream: numpy SeedSequence([SUITE_SALT, seed, U, I]) spawned into independent streams for the graph,
  units, incidents and closures. The salt keeps these scenarios unrelated to make_scenario / train.py
  streams even for the same integer seed. Same (seed, U, I, options) -> identical scenario.
* Area: square of side `side_km = BASE_SIDE_KM * sqrt((U + I) / BASE_ENTITIES)` clipped to
  [MIN_SIDE_KM, MAX_SIDE_KM]. With 30 entities the box is the 8 km box of make_scenario; larger instances
  keep roughly the same density of units and incidents, so per-response distances stay comparable
  across sizes (the scaling experiment then measures runtime, not an ever denser city).
* Road graph: N = clip(NODES_PER_ENTITY * (U + I), MIN_NODES, MAX_NODES) nodes uniform in the box,
  edges between nodes closer than 1.8 x the random-geometric-graph connectivity radius
  sqrt(ln N / (pi N)) (in unit-square coordinates), largest connected component kept, every road
  usable in both directions, length = straight length x winding ~ U(1.0, 1.4).
* Units: placed on uniformly random graph nodes; agency drawn from AGENCY_MIX
  (0 police / law enforcement, 1 fire, 2 medical), i.e. the same uniform mix as make_scenario.
* Incidents: uniformly random nodes (or the surge layout below); type uniform over INCIDENT_TYPES
  (DB keys, so slots and role affinity need no mapping); severity index uniform in 1..5 with labels
  {5: critical, 4: high, 3: medium, 2: low, 1: low} exactly as make_scenario, so 40 % low, 20 % each of
  medium/high/critical. Demand D_i = 2 * severity_index (the v1 metric). Arrival order = list order.
* Surge: SURGE_SHARE (70 %) of the incidents are placed on nodes inside one cell of the
  GRID_SIZE x GRID_SIZE grid (the hot cell is drawn from the non-empty cells), the rest uniformly; the
  incident list is then shuffled so arrival order mixes both groups.
* Road closures: a random permutation of the directed edges is drawn once per seed; a closure fraction
  c removes the first int(c * E) directed edges (same semantics as apply_road_closures: each directed
  edge independently, no connectivity repair). Closures are therefore nested: the 10 % closed set is a
  subset of the 20 % set for the same seed, which makes degradation curves paired.
  `closure_info="informed"`: methods see post-closure road distances. `"stale"`: methods see the
  pre-closure distances while metrics use the post-closure ones (dispatch on an outdated map).
* Unreachable pairs get UNREACHABLE_FACTOR x the box diagonal (finite, so every solver works) and are
  counted by the `unreachable_pairs` metric.
* Regions: GRID_SIZE x GRID_SIZE grid over the box, region id = row * GRID_SIZE + col, for every unit and
  incident (used by MCFP guidance).

Expected team-slot load with these distributions is about 1.48 required units per incident
(slots from resqnet.core.slots.target_team), so 20x10 and 50x30 have spare units, 100x60 is roughly
balanced and 150x150 is short of units.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components, dijkstra
from scipy.spatial import cKDTree

from resqnet.core.slots import target_team

from .pair_score import AGENCY_ROLE

SUITE_SALT = 20_261_229
BASE_SIDE_KM = 8.0
BASE_ENTITIES = 30
MIN_SIDE_KM = 4.0
MAX_SIDE_KM = 40.0
NODES_PER_ENTITY = 2.0
MIN_NODES = 60
MAX_NODES = 900
RADIUS_FACTOR = 1.8
WINDING = (1.0, 1.4)
UNREACHABLE_FACTOR = 1.5
GRID_SIZE = 3
SURGE_SHARE = 0.7

AGENCY_MIX = (1 / 3, 1 / 3, 1 / 3)  # police, fire, medical
INCIDENT_TYPES = ("fire", "medical", "accident", "natural_disaster", "other")
SEVERITY_LABEL = {5: "critical", 4: "high", 3: "medium", 2: "low", 1: "low"}


def required_slots(incident: dict) -> dict[int, int]:
    """Team slots {agency: count} the incident needs (resqnet.core.slots.target_team)."""
    return {a: n for a, n in target_team(incident["type"], incident["severity"]).items() if n > 0}


@dataclass
class Scenario:
    seed: int
    n_units: int
    n_incidents: int
    side_km: float
    grid_size: int
    node_xy: np.ndarray            # [N, 2] km
    edges: np.ndarray              # [E, 2] directed edges still open (node indices)
    edge_len: np.ndarray           # [E] km
    map_edges: np.ndarray          # directed edges the methods believe are open (= edges unless stale)
    map_edge_len: np.ndarray
    units: list[dict]
    incidents: list[dict]
    dist_km: np.ndarray            # [U, I] road km the methods see
    eval_dist_km: np.ndarray       # [U, I] road km the metrics use (actual roads)
    straight_km: np.ndarray        # [U, I] straight-line km
    unreachable: np.ndarray        # [U, I] bool, no road path in the actual (post-closure) graph
    meta: dict = field(default_factory=dict)

    @property
    def size_label(self) -> str:
        return f"{self.n_units}x{self.n_incidents}"

    @property
    def unit_regions(self) -> list[int]:
        return [u["region"] for u in self.units]

    @property
    def incident_regions(self) -> list[int]:
        return [i["region"] for i in self.incidents]

    def slots(self) -> list[dict[int, int]]:
        return [required_slots(inc) for inc in self.incidents]

    def to_networkx(self):
        """nx.DiGraph of the roads the methods see (node attr `pos` in km, edge attr `length`). Used by the v1 legacy scorer."""
        import networkx as nx

        G = nx.DiGraph()
        for n, (x, y) in enumerate(self.node_xy):
            G.add_node(n, pos=(float(x), float(y)))
        for (a, b), ln in zip(self.map_edges, self.map_edge_len):
            G.add_edge(int(a), int(b), length=float(ln))
        return G

    def fingerprint(self) -> str:
        """Short hash of everything a method can see; equal fingerprints mean identical scenarios."""
        import hashlib

        h = hashlib.sha256()
        h.update(np.ascontiguousarray(self.dist_km, dtype=np.float64).tobytes())
        h.update(np.ascontiguousarray(self.eval_dist_km, dtype=np.float64).tobytes())
        h.update(repr([(u["agency"], u["node"]) for u in self.units]).encode())
        h.update(repr([(i["type"], i["severity_idx"], i["node"]) for i in self.incidents]).encode())
        return h.hexdigest()[:16]


def region_of(x: float, y: float, side_km: float, grid_size: int) -> int:
    col = min(grid_size - 1, max(0, int(x / side_km * grid_size)))
    row = min(grid_size - 1, max(0, int(y / side_km * grid_size)))
    return row * grid_size + col


def side_for(n_units: int, n_incidents: int) -> float:
    return float(np.clip(BASE_SIDE_KM * math.sqrt((n_units + n_incidents) / BASE_ENTITIES), MIN_SIDE_KM, MAX_SIDE_KM))


def _road_graph(rng: np.random.Generator, n_nodes: int, side_km: float):
    pos = rng.random((n_nodes, 2))
    r = RADIUS_FACTOR * math.sqrt(math.log(n_nodes) / (math.pi * n_nodes))
    pairs = cKDTree(pos).query_pairs(r, output_type="ndarray")
    if len(pairs) == 0:
        pairs = np.zeros((0, 2), dtype=int)
    # Fixed edge order (the winding draws below follow it), independent of cKDTree's traversal order.
    pairs = pairs[np.lexsort((pairs[:, 1], pairs[:, 0]))]
    adj = coo_matrix((np.ones(len(pairs)), (pairs[:, 0], pairs[:, 1])), shape=(n_nodes, n_nodes))
    _, labels = connected_components(adj, directed=False)
    keep_label = np.bincount(labels).argmax()
    keep = np.flatnonzero(labels == keep_label)
    remap = -np.ones(n_nodes, dtype=int)
    remap[keep] = np.arange(len(keep))
    pairs = pairs[(labels[pairs[:, 0]] == keep_label) & (labels[pairs[:, 1]] == keep_label)]
    pairs = remap[pairs]
    xy = pos[keep] * side_km
    straight = np.linalg.norm(xy[pairs[:, 0]] - xy[pairs[:, 1]], axis=1)
    length = straight * rng.uniform(WINDING[0], WINDING[1], size=len(pairs))
    edges = np.concatenate([pairs, pairs[:, ::-1]], axis=0)
    edge_len = np.concatenate([length, length])
    return xy, edges, edge_len


def _road_dist(n_nodes: int, edges: np.ndarray, edge_len: np.ndarray, src_nodes: np.ndarray,
               dst_nodes: np.ndarray, unreachable_km: float) -> tuple[np.ndarray, np.ndarray]:
    # Duplicate (a, b) entries cannot occur: query_pairs returns each undirected pair once.
    adj = coo_matrix((edge_len, (edges[:, 0], edges[:, 1])), shape=(n_nodes, n_nodes)).tocsr()
    uniq, inv = np.unique(src_nodes, return_inverse=True)
    if len(uniq) == 0:
        return np.zeros((0, len(dst_nodes))), np.zeros((0, len(dst_nodes)), dtype=bool)
    D = dijkstra(adj, directed=True, indices=uniq)
    d = D[inv][:, dst_nodes]
    unreach = ~np.isfinite(d)
    d = np.where(unreach, unreachable_km, d)
    return d, unreach


def make_suite_scenario(seed: int, n_units: int, n_incidents: int, *, grid_size: int = GRID_SIZE,
                        closure_fraction: float = 0.0, closure_info: str = "informed", surge: bool = False,
                        surge_share: float = SURGE_SHARE, side_km: float | None = None,
                        agency_mix: tuple[float, float, float] | None = None) -> Scenario:
    """Build one scenario. See the module docstring for every distribution used."""
    if n_units < 1 or n_incidents < 1:
        raise ValueError("need at least one unit and one incident")
    if closure_info not in ("informed", "stale"):
        raise ValueError("closure_info must be 'informed' or 'stale'")
    if not 0.0 <= closure_fraction < 1.0:
        raise ValueError("closure_fraction must be in [0, 1)")
    ss = np.random.SeedSequence([SUITE_SALT, int(seed), int(n_units), int(n_incidents)])
    g_rng, u_rng, i_rng, c_rng = (np.random.default_rng(s) for s in ss.spawn(4))

    side = float(side_km) if side_km else side_for(n_units, n_incidents)
    n_nodes = int(np.clip(round(NODES_PER_ENTITY * (n_units + n_incidents)), MIN_NODES, MAX_NODES))
    xy, edges_full, len_full = _road_graph(g_rng, n_nodes, side)
    N = len(xy)
    unreachable_km = UNREACHABLE_FACTOR * side * math.sqrt(2.0)

    mix = np.asarray(agency_mix or AGENCY_MIX, dtype=float)
    mix = mix / mix.sum()
    u_nodes = u_rng.integers(0, N, size=n_units)
    u_agency = u_rng.choice(3, size=n_units, p=mix)

    regions = np.array([region_of(x, y, side, grid_size) for x, y in xy])
    hot_cell = None
    if surge:
        nonempty = np.unique(regions)
        hot_cell = int(i_rng.choice(nonempty))
        hot_nodes = np.flatnonzero(regions == hot_cell)
        n_hot = int(round(surge_share * n_incidents))
        i_nodes = np.concatenate([i_rng.choice(hot_nodes, size=n_hot),
                                  i_rng.integers(0, N, size=n_incidents - n_hot)])
        i_nodes = i_nodes[i_rng.permutation(n_incidents)]
    else:
        i_nodes = i_rng.integers(0, N, size=n_incidents)
    i_type = i_rng.integers(0, len(INCIDENT_TYPES), size=n_incidents)
    i_sev = i_rng.integers(1, 6, size=n_incidents)

    perm = c_rng.permutation(len(edges_full))
    n_close = int(len(edges_full) * closure_fraction)
    open_mask = np.ones(len(edges_full), dtype=bool)
    open_mask[perm[:n_close]] = False
    edges, edge_len = edges_full[open_mask], len_full[open_mask]

    d_closed, unreach = _road_dist(N, edges, edge_len, u_nodes, i_nodes, unreachable_km)
    if n_close and closure_info == "stale":
        d_full, _ = _road_dist(N, edges_full, len_full, u_nodes, i_nodes, unreachable_km)
    else:
        d_full = d_closed
    straight = np.linalg.norm(xy[u_nodes][:, None, :] - xy[i_nodes][None, :, :], axis=2)

    units = []
    for j in range(n_units):
        a = int(u_agency[j])
        x, y = xy[u_nodes[j]]
        units.append({"id": j + 1, "idx": j, "agency": a, "role": AGENCY_ROLE[a], "node": int(u_nodes[j]),
                      "x": float(x), "y": float(y), "region": int(regions[u_nodes[j]])})
    incidents = []
    for i in range(n_incidents):
        s = int(i_sev[i])
        x, y = xy[i_nodes[i]]
        incidents.append({"id": i + 1, "idx": i, "type": INCIDENT_TYPES[int(i_type[i])],
                          "severity": SEVERITY_LABEL[s], "severity_idx": s, "demand": 2.0 * s,
                          "node": int(i_nodes[i]), "x": float(x), "y": float(y),
                          "region": int(regions[i_nodes[i]]), "arrival": i, "assigned_agencies": []})

    return Scenario(
        seed=int(seed), n_units=n_units, n_incidents=n_incidents, side_km=side, grid_size=grid_size,
        node_xy=xy, edges=edges, edge_len=edge_len,
        map_edges=(edges_full if closure_info == "stale" else edges),
        map_edge_len=(len_full if closure_info == "stale" else edge_len), units=units, incidents=incidents,
        dist_km=(d_full if closure_info == "stale" else d_closed), eval_dist_km=d_closed,
        straight_km=straight, unreachable=unreach,
        meta={"n_nodes": N, "n_edges_full": int(len(edges_full)), "n_edges_closed": n_close,
              "closure_fraction": closure_fraction, "closure_info": closure_info, "surge": bool(surge),
              "surge_share": surge_share if surge else 0.0, "hot_cell": hot_cell,
              "unreachable_km": unreachable_km},
    )


def make_toy_scenario(unit_agencies: list[int], incidents: list[tuple[str, int]], dist_km, *,
                      grid_size: int = 1, unit_regions: list[int] | None = None,
                      incident_regions: list[int] | None = None) -> Scenario:
    """Hand-built scenario for tests: unit agencies, incidents as (type, severity_idx), a [U, I] distance matrix."""
    d = np.asarray(dist_km, dtype=float)
    U, I = len(unit_agencies), len(incidents)
    if d.shape != (U, I):
        raise ValueError(f"dist_km must be {U}x{I}")
    units = [{"id": j + 1, "idx": j, "agency": int(a), "role": AGENCY_ROLE[int(a)], "node": -1, "x": 0.0, "y": 0.0,
              "region": int(unit_regions[j]) if unit_regions else 0} for j, a in enumerate(unit_agencies)]
    incs = [{"id": i + 1, "idx": i, "type": t, "severity": SEVERITY_LABEL[int(s)], "severity_idx": int(s),
             "demand": 2.0 * int(s), "node": -1, "x": 0.0, "y": 0.0,
             "region": int(incident_regions[i]) if incident_regions else 0, "arrival": i, "assigned_agencies": []}
            for i, (t, s) in enumerate(incidents)]
    return Scenario(seed=-1, n_units=U, n_incidents=I, side_km=1.0, grid_size=grid_size,
                    node_xy=np.zeros((0, 2)), edges=np.zeros((0, 2), dtype=int), edge_len=np.zeros(0),
                    map_edges=np.zeros((0, 2), dtype=int), map_edge_len=np.zeros(0),
                    units=units, incidents=incs, dist_km=d, eval_dist_km=d.copy(), straight_km=d.copy(),
                    unreachable=np.zeros((U, I), dtype=bool), meta={"toy": True})


def mcfp_inputs(scn: Scenario) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(supplies, demands, costs) for HighLevelPlanner(grid_size**2).solve_mcfp.

    supplies[r] = number of units in region r; demands[r] = required team slots of the incidents in r;
    costs[a, b] = road km (graph the methods see) between the graph nodes closest to the centres of
    cells a and b (pre-closure map when closure_info is stale), 0 on the diagonal. Toy scenarios without a graph use centre-to-centre straight km.
    """
    g = scn.grid_size
    R = g * g
    supplies = np.zeros(R)
    demands = np.zeros(R)
    for u in scn.units:
        supplies[u["region"]] += 1
    for inc in scn.incidents:
        demands[inc["region"]] += sum(required_slots(inc).values())
    centres = np.array([((c + 0.5) * scn.side_km / g, (r + 0.5) * scn.side_km / g) for r in range(g) for c in range(g)])
    if len(scn.node_xy) == 0:
        costs = np.linalg.norm(centres[:, None, :] - centres[None, :, :], axis=2)
    else:
        rep = np.array([int(np.argmin(np.linalg.norm(scn.node_xy - c, axis=1))) for c in centres])
        costs, _ = _road_dist(len(scn.node_xy), scn.map_edges, scn.map_edge_len, rep, rep, scn.meta["unreachable_km"])
    np.fill_diagonal(costs, 0.0)
    return supplies, demands, costs
