"""Methods of spec section 5 behind one signature.

    fn(scenario, **params) -> (assignment, meta)

`assignment` is a list of (unit_idx, incident_idx) with each unit at most once; `meta` is a dict with at least
`multi_unit` (True if the method may send several units to one incident) plus method-specific numbers.
A method that cannot run on an instance raises `MethodSkipped(reason)`; the runner logs the reason and
writes it to skipped.csv. Nothing is ever silently replaced by another method.

Keys (see METHODS):
    resqnet                  solve_rounds v2 defaults: slots, synergy, 3 rounds, no neural, no MCFP
    resqnet_mcfp             + mcfp_guidance=True with HighLevelPlanner.solve_mcfp flows over the region grid
    resqnet_neural           + neural scorer from weights/ only if weights/manifest.json validates the domain
    resqnet_neural_ungated   neural scorer loaded even if the gate failed (neural experiment only; meta
                             records neural_gate_passed so the paper can say which model it is)
    greedy_nearest           incidents by severity (then arrival) take the nearest free unit of each required
                             agency until the team slots are full
    hungarian_distance       one-to-one Hungarian on road distance only
    teacher_hungarian        one-to-one Hungarian on the analytic score
    round_robin              one-to-one: incidents in arrival order take the next free unit in a fixed rotation
    greedy_delta_j           add the (free unit, incident) pair with the largest gain in the fixed J until no gain
    exact_mip / exact_mip_syn  exact slot-capacity optimum (exact_mip.py), U*I <= 400 only
    legacy_v1_neural         the frozen v1 pipeline (weights/legacy-v1 + v1 features + Hungarian on
                             0.5 P + 0.5 sigmoid(logits)), for the neural experiment

Methods only see `scenario.dist_km` (the map they are given) and never `eval_dist_km`.
"""
from __future__ import annotations

import inspect
import json
import logging
import sys
from functools import partial
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

from .exact_mip import exact_mip_method
from .metrics import DEFAULT_LAMBDA_PER_MIN, J_WEIGHTS, POPCOUNT, SYNERGY, UNIT_GAIN, transit_minutes
from .pair_score import DEFAULT_WEIGHTS, score_matrix
from .scenarios import Scenario, mcfp_inputs, required_slots

logger = logging.getLogger(__name__)

MODULE_ROOT = Path(__file__).resolve().parents[2]   # resqnet-module2/
DEFAULT_WEIGHTS_DIR = MODULE_ROOT / "weights"
LEGACY_V1_CKPT = MODULE_ROOT / "weights" / "legacy-v1" / "resqnet_scorer.pt"
DEFAULT_MAX_ROUNDS = 3  # explicit, so RESQNET_MAX_ROUNDS in the environment cannot change experiments
V2_KWARGS = ("use_slots", "use_synergy", "mcfp_guidance", "personnel_regions", "incident_regions",
             "refresh_neural_each_round")


class MethodSkipped(Exception):
    """The method cannot run on this instance or in this environment; the message is the logged reason."""


# --------------------------------------------------------------------------------------------- resqnet

def _solve_rounds_v2():
    from resqnet.core.dispatch_rounds import solve_rounds

    params = inspect.signature(solve_rounds).parameters
    missing = [k for k in V2_KWARGS if k not in params]
    if missing:
        raise RuntimeError(f"resqnet.core.dispatch_rounds.solve_rounds lacks the v2 keyword arguments {missing} "
                           "(spec section 2); merge the allocator fixes first")
    return solve_rounds


_NEURAL_CACHE: dict[tuple, object] = {}


def _load_neural(weights_dir: Path, domain: str, require_gate: bool):
    """(NeuralScorer, gate_passed). Raises MethodSkipped with the reason; results (and refusals) are cached."""
    key = (str(weights_dir), domain, require_gate)
    if key in _NEURAL_CACHE:
        hit = _NEURAL_CACHE[key]
        if isinstance(hit, MethodSkipped):
            raise hit
        return hit
    try:
        out = _load_neural_uncached(Path(weights_dir), domain, require_gate)
    except MethodSkipped as exc:
        logger.warning("neural scorer skipped: %s", exc)
        _NEURAL_CACHE[key] = exc
        raise
    _NEURAL_CACHE[key] = out
    return out


def _load_neural_uncached(weights_dir: Path, domain: str, require_gate: bool):
    mpath, pt = weights_dir / "manifest.json", weights_dir / "resqnet_scorer.pt"
    if not mpath.exists() or not pt.exists():
        raise MethodSkipped(f"{mpath} or {pt} missing")
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    gate = bool(manifest.get("validated", False)) and domain in manifest.get("domains", [])
    if require_gate:
        if not gate:
            raise MethodSkipped(f"manifest does not validate domain '{domain}' (validated={manifest.get('validated')}, "
                                f"domains={manifest.get('domains')})")
        from resqnet.inference.neural_scorer import NeuralScorer

        ns = NeuralScorer.try_load(weights_dir, domain=domain)
        if ns is None:
            raise MethodSkipped("NeuralScorer.try_load refused the checkpoint (see its log line)")
        return ns, True
    # Ungated: same construction as NeuralScorer.try_load, without the validated/domain check.
    import torch

    from resqnet.core.features import GCN_HEADS, GCN_IN_CHANNELS, GCN_OUT_CHANNELS, NODE_RAW_DIM, PAIR_DIM
    from resqnet.inference.neural_scorer import NeuralScorer
    from resqnet.models.evolve_gcn import EvolvingGCNConv
    from resqnet.models.pair_scorer import PairwiseTransformerScorer

    fd = manifest.get("feature_dims", {})
    if (fd.get("gcn_in"), fd.get("gcn_out"), fd.get("node"), fd.get("pair")) != (GCN_IN_CHANNELS, GCN_OUT_CHANNELS, NODE_RAW_DIM, PAIR_DIM):
        raise MethodSkipped(f"feature dims in manifest {fd} do not match the code")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    ck = torch.load(pt, map_location=device, weights_only=True)
    gcn = EvolvingGCNConv(in_channels=GCN_IN_CHANNELS, out_channels=GCN_OUT_CHANNELS, heads=GCN_HEADS).to(device)
    gcn.load_state_dict(ck["gcn"], strict=True)
    gcn.eval()
    gcn.reset_state()
    scorer = PairwiseTransformerScorer(node_dim=GCN_OUT_CHANNELS, agency_dim=3, inc_attr_dim=NODE_RAW_DIM, pair_dim=PAIR_DIM,
                                       hidden=manifest.get("hyperparams", {}).get("hidden", 64)).to(device)
    scorer.load_state_dict(ck["scorer"], strict=True)
    scorer.eval()
    logger.warning("neural scorer loaded WITHOUT gate (validated=%s, domains=%s)", manifest.get("validated"), manifest.get("domains"))
    return NeuralScorer(gcn, scorer, manifest), gate


def resqnet(scn: Scenario, max_rounds: int = DEFAULT_MAX_ROUNDS, use_slots: bool = True, use_synergy: bool = True,
            mcfp: bool = False, neural: bool = False, weights=None, neural_blend: float = 0.3,
            refresh_neural_each_round: bool = True, weights_dir=None, domain: str = "road",
            require_gate: bool = True, **_):
    """solve_rounds v2 on the analytic score (pair_score.score_matrix on scenario.dist_km).

    Neural variant: GCN embeddings over the unit/incident graph built with road distances (domain "road")
    or straight-line distances (domain "knn"); pair features on straight-line distance (pair_dist_km), as in
    train.py. MCFP variant: flows from HighLevelPlanner(grid_size**2).solve_mcfp(mcfp_inputs(scenario)).
    """
    solve_rounds = _solve_rounds_v2()
    S = score_matrix(scn.units, scn.incidents, scn.dist_km, weights)

    def score_fn(person, incident, _present=None):
        return float(S[person["idx"], incident["idx"]])

    incidents = [dict(inc, assigned_agencies=[]) for inc in scn.incidents]
    personnel = [dict(u) for u in scn.units]
    kwargs = dict(max_rounds=int(max_rounds), use_slots=bool(use_slots), use_synergy=bool(use_synergy),
                  refresh_neural_each_round=bool(refresh_neural_each_round))
    meta: dict = {"multi_unit": bool(use_slots)}
    if mcfp:
        from resqnet.middle_loop.hlp_agent import HighLevelPlanner

        sup, dem, cost = mcfp_inputs(scn)
        flows = HighLevelPlanner(scn.grid_size ** 2).solve_mcfp(sup, dem, cost)
        kwargs.update(mcfp_guidance=True, mcfp_flows=np.asarray(flows), personnel_regions=list(scn.unit_regions),
                      incident_regions=list(scn.incident_regions))
        meta["mcfp_cross_region_flow"] = float(np.asarray(flows).sum() - np.trace(np.asarray(flows)))
    if neural:
        import torch

        from resqnet.core.slots import open_slots, target_team
        from resqnet.inference import featurize as F

        ns, gate = _load_neural(Path(weights_dir) if weights_dir else DEFAULT_WEIGHTS_DIR, domain, require_gate)
        dev = next(ns.gcn.parameters()).device
        road = torch.tensor(scn.dist_km, dtype=torch.float32)
        sl = torch.tensor(scn.straight_km, dtype=torch.float32)
        open_ = {inc["id"]: open_slots(target_team(inc["type"], inc["severity"]), []) for inc in incidents}
        with torch.no_grad():
            ns.reset_episode()
            emb = F.embeddings(ns.gcn, personnel, incidents, road if domain == "road" else sl, open_, device=dev)
        kwargs.update(neural_scorer=ns, gcn_embeddings=emb, pair_dist_km=sl, neural_blend=float(neural_blend))
        meta["neural_gate_passed"] = float(gate)
    matches = solve_rounds(incidents, personnel, score_fn, **kwargs)
    assignment = [(int(m["personnel"]["idx"]), int(m["incident"]["idx"])) for m in matches]
    meta["rounds_used"] = float(max((m.get("round", 0) for m in matches), default=0))
    return assignment, meta


# ------------------------------------------------------------------------------------------ baselines

def greedy_nearest(scn: Scenario, **_):
    """Severity order (ties: arrival), each incident takes the nearest free unit of each required agency
    until its team slots are full (equivalently: the k nearest free units of each agency with k open slots)."""
    order = sorted(range(scn.n_incidents), key=lambda i: (-scn.incidents[i]["severity_idx"], scn.incidents[i]["arrival"]))
    agency = np.array([u["agency"] for u in scn.units])
    free = np.ones(scn.n_units, dtype=bool)
    out = []
    for i in order:
        for a, k in sorted(required_slots(scn.incidents[i]).items()):
            cand = np.flatnonzero(free & (agency == a))
            if cand.size == 0:
                continue
            take = cand[np.argsort(scn.dist_km[cand, i], kind="stable")[:k]]
            for u in take:
                out.append((int(u), i))
                free[u] = False
    return out, {"multi_unit": True}


def hungarian_distance(scn: Scenario, **_):
    r, c = linear_sum_assignment(scn.dist_km)
    return [(int(u), int(i)) for u, i in zip(r, c)], {"multi_unit": False}


def teacher_hungarian(scn: Scenario, weights=None, **_):
    S = score_matrix(scn.units, scn.incidents, scn.dist_km, weights)
    r, c = linear_sum_assignment(-S)
    return [(int(u), int(i)) for u, i in zip(r, c)], {"multi_unit": False}


def round_robin(scn: Scenario, **_):
    """Strictly one-to-one. Incidents in arrival order; a pointer walks the units in their fixed list order
    (the rotation) and each incident takes the next free unit. Stops when units or incidents run out."""
    order = sorted(range(scn.n_incidents), key=lambda i: scn.incidents[i]["arrival"])
    out = []
    ptr = 0
    for i in order:
        if ptr >= scn.n_units:
            break
        out.append((ptr, i))
        ptr += 1
    return out, {"multi_unit": False}


def greedy_delta_j(scn: Scenario, lam: float = DEFAULT_LAMBDA_PER_MIN, tol: float = 1e-12, **_):
    """Add the (free unit, any incident) pair with the largest gain in J (fixed Gini) until no pair gains.

    J is evaluated exactly (metrics.compute_metrics on scenario.dist_km, same lambda) but incrementally:
    a candidate changes only one incident's utility, so E, S, min_f and the Gini (via the pairwise
    absolute-difference form sum_jk |f_j - f_k| / (2 n sum f) with sorted prefix sums) are updated in
    O(log I) per candidate, vectorised over all U x I candidates. Ties: lowest unit index, then incident.
    """
    U, I = scn.n_units, scn.n_incidents
    ag = np.array([u["agency"] for u in scn.units])
    bit = (1 << ag).astype(int)
    gainB = score_matrix(scn.units, scn.incidents, scn.dist_km, DEFAULT_WEIGHTS) * UNIT_GAIN
    t = transit_minutes(scn.dist_km, ag)
    D = np.array([inc["demand"] for inc in scn.incidents], dtype=float)
    sumD = D.sum()
    base, tsum, cnt = np.zeros(I), np.zeros(I), np.zeros(I)
    mask = np.zeros(I, dtype=int)
    util, f = np.zeros(I), np.zeros(I)
    free = np.ones(U, dtype=bool)
    wE, wF, wM = J_WEIGHTS
    J_cur = 0.0
    out = []
    ar = np.arange(I)
    while free.any():
        fu = np.flatnonzero(free)
        up = np.minimum((base[None, :] + gainB[fu]) * SYNERGY[POPCOUNT[mask[None, :] | bit[fu][:, None]]]
                        * np.exp(-lam * (tsum[None, :] + t[fu]) / (cnt[None, :] + 1.0)), D[None, :])
        x = up / D[None, :]
        Ep = (util.sum() - util[None, :] + up) / sumD
        unserved = cnt == 0
        Sp = ((~unserved).sum() + unserved[None, :]) / I
        order = np.argsort(f, kind="stable")
        s = f[order]
        if I == 1:
            excl = np.full(I, np.inf)
        else:
            excl = np.where(ar == order[0], s[1], s[0])
        minp = np.minimum(excl[None, :], x)
        P = np.concatenate([[0.0], np.cumsum(s)])
        T = P[-1]
        A = 2.0 * np.sum((2.0 * ar - I + 1.0) * s)

        def absdev(v):
            m = np.searchsorted(s, v, side="right")
            return v * m - P[m] + (T - P[m]) - v * (I - m)

        Ap = A - 2.0 * absdev(f)[None, :] + 2.0 * (absdev(x) - np.abs(x - f[None, :]))
        Tn = T - f[None, :] + x
        Gp = np.where(Tn > 0, Ap / (2.0 * I * np.where(Tn > 0, Tn, 1.0)), 1.0)
        Jp = wE * Ep + wF * (1.0 - Gp) * Sp + wM * minp
        k = int(np.argmax(Jp))
        r, i = divmod(k, I)
        if Jp[r, i] - J_cur <= tol:
            break
        u = int(fu[r])
        out.append((u, i))
        base[i] += gainB[u, i]
        mask[i] |= bit[u]
        tsum[i] += t[u, i]
        cnt[i] += 1
        util[i] = up[r, i]
        f[i] = x[r, i]
        free[u] = False
        J_cur = float(Jp[r, i])
    return out, {"multi_unit": True, "greedy_J_internal": J_cur}


# ------------------------------------------------------------------------------------------ legacy v1

_LEGACY_CACHE: dict[str, object] = {}


def legacy_v1_neural(scn: Scenario, weights_path=None, **_):
    """Frozen v1 pipeline (scripts/run_benchmarks_and_ablations.solve_resqnet_neural) on a v2 scenario."""
    path = Path(weights_path) if weights_path else LEGACY_V1_CKPT
    if not path.exists():
        raise MethodSkipped(f"{path} missing")
    import torch

    from resqnet.core.features import GCN_HEADS, GCN_IN_CHANNELS, GCN_OUT_CHANNELS, NODE_RAW_DIM, PAIR_DIM
    from resqnet.models.evolve_gcn import EvolvingGCNConv
    from resqnet.models.pair_scorer import PairwiseTransformerScorer

    legacy_dir = str(MODULE_ROOT / "scripts" / "legacy")
    if legacy_dir not in sys.path:
        sys.path.insert(0, legacy_dir)
    from features_v1 import build_graph_node_features, build_incident_features, build_pair_features

    if str(path) not in _LEGACY_CACHE:
        ck = torch.load(path, map_location="cpu", weights_only=True)
        gcn = EvolvingGCNConv(in_channels=GCN_IN_CHANNELS, out_channels=GCN_OUT_CHANNELS, heads=GCN_HEADS)
        scorer = PairwiseTransformerScorer(node_dim=GCN_OUT_CHANNELS, agency_dim=3, inc_attr_dim=NODE_RAW_DIM,
                                           pair_dim=PAIR_DIM, hidden=64)
        gcn.load_state_dict(ck["gcn"])
        scorer.load_state_dict(ck["scorer"])
        gcn.eval()
        scorer.eval()
        _LEGACY_CACHE[str(path)] = (gcn, scorer)
    gcn, scorer = _LEGACY_CACHE[str(path)]
    units = scn.units
    incs = [dict(inc, type=("disaster" if inc["type"] == "natural_disaster" else inc["type"])) for inc in scn.incidents]
    DG = scn.to_networkx()
    with torch.no_grad():
        gcn.reset_state()
        X, node_to_idx = build_graph_node_features(DG, incs, units)
        edges = [[node_to_idx[a], node_to_idx[b]] for a, b in DG.edges()]
        ei = torch.tensor(edges, dtype=torch.long).t().contiguous() if edges else torch.empty((2, 0), dtype=torch.long)
        node_emb = gcn(X, ei)
        unit_emb = node_emb[[node_to_idx[u["node"]] for u in units]].unsqueeze(0)
        inc_emb = node_emb[[node_to_idx[i["node"]] for i in incs]].unsqueeze(0)
        unit_ag = torch.zeros((1, len(units), 3))
        for k, u in enumerate(units):
            unit_ag[0, k, u["agency"]] = 1.0
        inc_attr = build_incident_features(incs).unsqueeze(0)
        pf = build_pair_features(units, incs, scn.dist_km)
        logits = scorer(unit_emb, unit_ag, inc_emb, inc_attr, pf).squeeze(0).cpu().numpy()
    P = score_matrix(scn.units, scn.incidents, scn.dist_km, DEFAULT_WEIGHTS)
    P_final = 0.5 * P + 0.5 / (1.0 + np.exp(-logits))
    r, c = linear_sum_assignment(-P_final)
    return [(int(u), int(i)) for u, i in zip(r, c)], {"multi_unit": False}


# ------------------------------------------------------------------------------------------- registry

METHODS = {
    "resqnet": resqnet,
    "resqnet_mcfp": partial(resqnet, mcfp=True),
    "resqnet_neural": partial(resqnet, neural=True),
    "resqnet_neural_ungated": partial(resqnet, neural=True, require_gate=False),
    "greedy_nearest": greedy_nearest,
    "hungarian_distance": hungarian_distance,
    "teacher_hungarian": teacher_hungarian,
    "round_robin": round_robin,
    "greedy_delta_j": greedy_delta_j,
    "exact_mip": partial(exact_mip_method, objective="linear"),
    "exact_mip_syn": partial(exact_mip_method, objective="synergy"),
    "legacy_v1_neural": legacy_v1_neural,
}
NEEDS_TORCH = {"resqnet", "resqnet_mcfp", "resqnet_neural", "resqnet_neural_ungated", "legacy_v1_neural"}
ONE_TO_ONE = {"hungarian_distance", "teacher_hungarian", "round_robin", "legacy_v1_neural"}
KNOWN_PARAMS = {"weights", "lam", "max_rounds", "use_slots", "use_synergy", "mcfp", "neural", "neural_blend",
                "refresh_neural_each_round", "weights_dir", "domain", "require_gate", "objective", "max_vars",
                "time_limit_s", "weights_path", "tol"}


def run_method(key: str, scn: Scenario, params: dict | None = None):
    """Call METHODS[key](scn, **params). Unknown keys or params raise; MethodSkipped propagates."""
    if key not in METHODS:
        raise KeyError(f"unknown method '{key}'; known: {sorted(METHODS)}")
    params = dict(params or {})
    bad = set(params) - KNOWN_PARAMS
    if bad:
        raise KeyError(f"unknown method params {sorted(bad)}")
    if "weights" in params and params["weights"] is not None:
        params["weights"] = tuple(float(w) for w in params["weights"])
    return METHODS[key](scn, **params)
