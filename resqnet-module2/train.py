"""Train the EvolvingGCN + pairwise transformer scorer by imitation, with a real validation gate.

Previous version: the loss was computed on random tensors unrelated to the model, `validated`
was hard-coded True and the manifest metrics were placeholders. This replaces it.

Setup
  * Scenarios: resqnet.training.scenarios.make_scenario (random road network, units, incidents).
    Seed ranges (docs/research/ALLOCATION_EXPERIMENTS_SPEC.md s.6): validation uses the tuning range
    0-199; training and the internal holdout use 10000+ (never evaluated anywhere else). The
    reported test ranges 200-249 (v1) and 1000-1999 (v2) are refused for every split.
  * Incident types go through core.scoring.canonical_affinity_key, so "disaster" scenarios get the
    natural_disaster role affinity and team table in the teacher, the features and the utility.
  * Teacher: solve_rounds v2 defaults (team slots, marginal synergy, multi-round Hungarian, no
    neural, no MCFP) on the analytic score with ROAD distances (resqnet.training.teacher).
  * Student: GCN over a unit/incident graph + pair scorer, trained with BCE to predict the
    teacher's assignments. Pair features always use STRAIGHT-LINE distance (what the live
    worker has); the graph edges carry road distance ("road" domain) or straight-line ("knn").
  * Metric: regret = (U_teacher - U_policy) / U_teacher, where U = sum of road-distance analytic
    scores of the chosen assignments. Policies: straight-line solve_rounds (baseline) vs
    straight-line solve_rounds blended with the student (NEURAL_BLEND).
  * Gate (per domain): mean val regret of student < baseline. Only passing domains are written
    to manifest["domains"]; NeuralScorer.try_load refuses any other domain, and refuses the
    whole checkpoint when no domain passes (validated = false). Every number in manifest.json is
    computed in this run; nothing is filled in by hand.

    uv run python train.py                          # full run into weights/ (CPU, tens of minutes)
    uv run python train.py --out-dir weights/v2     # same, other directory
    uv run python train.py --quick                  # smoke run into weights/quick/, never validated
"""
import argparse
import json
import random
import statistics
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import networkx as nx
import torch
import torch.nn as nn

from resqnet.core.dispatch_rounds import solve_rounds
from resqnet.core.features import GCN_HEADS, GCN_IN_CHANNELS, GCN_OUT_CHANNELS, NODE_RAW_DIM, PAIR_DIM
from resqnet.core.scoring import analytic_pair_score, canonical_affinity_key
from resqnet.core.slots import open_slots, target_team
from resqnet.inference import featurize as F
from resqnet.inference.neural_scorer import NeuralScorer
from resqnet.models.evolve_gcn import EvolvingGCNConv
from resqnet.models.pair_scorer import PairwiseTransformerScorer
from resqnet.training.scenarios import make_scenario
from resqnet.training.teacher import teacher_matches, teacher_score_fn

NEURAL_BLEND = 0.3
UNREACHABLE_KM = 50.0
MAX_ROUNDS = 3

# Seed ranges reported in papers (spec s.6). No training, validation or holdout scenario may use them.
RESERVED_SEED_RANGES = {"v1_test": (200, 249), "v2_test": (1000, 1999)}
DEFAULT_TRAIN_SEEDS = "10000-11499"
DEFAULT_VAL_SEEDS = "0-199"        # spec tuning range (never reported)
DEFAULT_HOLDOUT_SEEDS = "11500-11699"
QUICK_SIZES = {"train": 64, "val": 16, "holdout": 16}


def seed_range(text):
    """'a-b' (inclusive) or a single int -> list of ints."""
    text = str(text).strip()
    if "-" in text:
        lo, hi = (int(x) for x in text.split("-", 1))
    else:
        lo = hi = int(text)
    if lo < 0 or hi < lo:
        raise argparse.ArgumentTypeError(f"bad seed range {text!r}; use e.g. 0-199")
    return list(range(lo, hi + 1))


def check_seeds(splits):
    """Refuse reserved test seeds and overlapping splits."""
    for name, seeds in splits.items():
        for label, (lo, hi) in RESERVED_SEED_RANGES.items():
            bad = [s for s in seeds if lo <= s <= hi]
            if bad:
                raise SystemExit(f"--{name}-seeds uses reserved {label} seeds {lo}-{hi} (e.g. {bad[0]}); "
                                 "these are only for reported evaluation")
    names = list(splits)
    for a in range(len(names)):
        for b in range(a + 1, len(names)):
            common = set(splits[names[a]]) & set(splits[names[b]])
            if common:
                raise SystemExit(f"--{names[a]}-seeds and --{names[b]}-seeds overlap (e.g. {min(common)})")


def get_args():
    p = argparse.ArgumentParser()
    p.add_argument("--train-seeds", type=seed_range, default=seed_range(DEFAULT_TRAIN_SEEDS),
                   help=f"inclusive range, default {DEFAULT_TRAIN_SEEDS}")
    p.add_argument("--val-seeds", type=seed_range, default=seed_range(DEFAULT_VAL_SEEDS),
                   help=f"inclusive range, default {DEFAULT_VAL_SEEDS} (tuning range; drives the gate)")
    p.add_argument("--holdout-seeds", type=seed_range, default=seed_range(DEFAULT_HOLDOUT_SEEDS),
                   help=f"inclusive range, default {DEFAULT_HOLDOUT_SEEDS} (sanity check only, not a paper result)")
    p.add_argument("--epochs", type=int, default=12)
    p.add_argument("--batch", type=int, default=16)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--wd", type=float, default=1e-4)
    p.add_argument("--hidden", type=int, default=64)
    p.add_argument("--seed", type=int, default=1337, help="torch / shuffle seed")
    p.add_argument("--out-dir", "--out", dest="out_dir", type=str, default=None,
                   help="where resqnet_scorer.pt and manifest.json go (default weights/, or weights/quick/ with --quick)")
    p.add_argument("--quick", action="store_true", help="tiny smoke run; never validated")
    args = p.parse_args()
    if args.quick:
        args.train_seeds = args.train_seeds[:QUICK_SIZES["train"]]
        args.val_seeds = args.val_seeds[:QUICK_SIZES["val"]]
        args.holdout_seeds = args.holdout_seeds[:QUICK_SIZES["holdout"]]
        args.epochs = 1
    if args.out_dir is None:
        # A smoke run must never overwrite the real checkpoint and manifest.
        args.out_dir = "weights/quick" if args.quick else "weights"
    check_seeds({"train": args.train_seeds, "val": args.val_seeds, "holdout": args.holdout_seeds})
    return args


def describe(seeds):
    return {"first": seeds[0], "last": seeds[-1], "n": len(seeds)} if seeds else {"n": 0}


def build(seed):
    sc = make_scenario(seed, "road")
    G = sc["graph"]
    units = [{"id": k + 1, "agency": u["agency"], "role": F.AGENCY_ROLE[u["agency"]], "node": u["node"]}
             for k, u in enumerate(sc["units"])]
    incidents = [{"id": k + 1, "type": canonical_affinity_key(i["type"]),
                  "severity": i["severity"], "node": i["node"], "assigned_agencies": []}
                 for k, i in enumerate(sc["incidents"])]
    U, I = len(units), len(incidents)
    road = torch.full((U, I), UNREACHABLE_KM)
    sl = torch.zeros((U, I))
    for ui, u in enumerate(units):
        lengths = nx.single_source_dijkstra_path_length(G, u["node"], weight="length")
        pu = G.nodes[u["node"]]["pos"]
        for ii, inc in enumerate(incidents):
            if inc["node"] in lengths:
                road[ui, ii] = float(lengths[inc["node"]])
            pi = G.nodes[inc["node"]]["pos"]
            sl[ui, ii] = ((pu[0] - pi[0]) ** 2 + (pu[1] - pi[1]) ** 2) ** 0.5 * 8.0
    opn = {inc["id"]: open_slots(target_team(inc["type"], inc["severity"]), []) for inc in incidents}
    teacher = teacher_matches(units, incidents, road, max_rounds=MAX_ROUNDS)
    y = torch.zeros((U, I))
    idx_u = {u["id"]: k for k, u in enumerate(units)}
    idx_i = {i["id"]: k for k, i in enumerate(incidents)}
    for m in teacher:
        y[idx_u[m["personnel"]["id"]], idx_i[m["incident"]["id"]]] = 1.0
    return {"units": units, "incidents": incidents, "road": road, "sl": sl, "open": opn, "y": y,
            "teacher_util": utility(teacher, units, incidents, road)}


def run_policy(units, incidents, dist, neural=None, emb=None, max_rounds=MAX_ROUNDS):
    """solve_rounds v2 with the analytic score on `dist`, optionally blended with the student."""
    return solve_rounds([dict(i) for i in incidents], [dict(u) for u in units], teacher_score_fn(dist, units, incidents),
                        max_rounds=max_rounds, neural_scorer=neural, gcn_embeddings=emb, pair_dist_km=dist,
                        neural_blend=NEURAL_BLEND, use_slots=True, use_synergy=True, mcfp_guidance=False,
                        refresh_neural_each_round=True)


def utility(matches, units, incidents, road):
    iu = {u["id"]: k for k, u in enumerate(units)}
    ii = {i["id"]: k for k, i in enumerate(incidents)}
    return sum(analytic_pair_score(float(road[iu[m["personnel"]["id"]], ii[m["incident"]["id"]]]), m["personnel"]["role"],
                                   m["incident"]["type"], m["incident"]["severity"]) for m in matches)


def regret(util, teacher_util):
    return 0.0 if teacher_util <= 0 else max(0.0, (teacher_util - util) / teacher_util)


@torch.no_grad()
def evaluate(gcn, scorer, data, domain, manifest):
    gcn.eval()
    scorer.eval()
    ns = NeuralScorer(gcn, scorer, manifest)
    base, stud = [], []
    for d in data:
        if not d["units"] or not d["incidents"]:
            continue
        gcn.reset_state()
        graph_dist = d["road"] if domain == "road" else d["sl"]
        emb = F.embeddings(gcn, d["units"], d["incidents"], graph_dist, d["open"])
        b = run_policy(d["units"], d["incidents"], d["sl"])
        s = run_policy(d["units"], d["incidents"], d["sl"], neural=ns, emb=emb)
        base.append(regret(utility(b, d["units"], d["incidents"], d["road"]), d["teacher_util"]))
        stud.append(regret(utility(s, d["units"], d["incidents"], d["road"]), d["teacher_util"]))
    gcn.train()
    scorer.train()
    if not base:
        return {"baseline_regret": None, "student_regret": None, "n": 0}
    return {"baseline_regret": statistics.mean(base), "student_regret": statistics.mean(stud), "n": len(base)}


def passes_gate(m):
    return m["n"] > 0 and m["student_regret"] < m["baseline_regret"]


def main():
    args = get_args()
    t0 = time.time()
    train = [build(s) for s in args.train_seeds]
    val = [build(s) for s in args.val_seeds]
    test = [build(s) for s in args.holdout_seeds]
    print(f"built {len(train)}/{len(val)}/{len(test)} train/val/holdout scenarios in {time.time() - t0:.0f}s")
    # make_scenario reseeds random / numpy / torch, so seed model init and shuffling afterwards.
    torch.manual_seed(args.seed)
    random.seed(args.seed)

    gcn = EvolvingGCNConv(GCN_IN_CHANNELS, GCN_OUT_CHANNELS, heads=GCN_HEADS)
    scorer = PairwiseTransformerScorer(node_dim=GCN_OUT_CHANNELS, agency_dim=3, inc_attr_dim=NODE_RAW_DIM,
                                       pair_dim=PAIR_DIM, hidden=args.hidden)
    params = list(gcn.parameters()) + list(scorer.parameters())
    opt = torch.optim.AdamW(params, lr=args.lr, weight_decay=args.wd)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs)
    pos = sum(float(d["y"].sum()) for d in train)
    neg = sum(d["y"].numel() for d in train) - pos
    bce = nn.BCEWithLogitsLoss(pos_weight=torch.tensor(max(1.0, neg / max(pos, 1.0))))
    manifest = {"validated": True, "domains": ["road", "knn"]}  # provisional, for evaluate()

    history = []
    for epoch in range(args.epochs):
        random.shuffle(train)
        total, steps = 0.0, 0
        opt.zero_grad()
        for k, d in enumerate(train):
            if not d["units"] or not d["incidents"]:
                continue
            gcn.reset_state()
            domain = random.choice(["road", "knn"])
            emb = F.embeddings(gcn, d["units"], d["incidents"], d["road"] if domain == "road" else d["sl"], d["open"])
            lg = F.logits(scorer, emb, d["units"], d["incidents"], d["sl"], d["open"], {})
            loss = bce(lg, d["y"]) / args.batch
            loss.backward()
            total += float(loss) * args.batch
            steps += 1
            if (k + 1) % args.batch == 0:
                nn.utils.clip_grad_norm_(params, 1.0)
                opt.step()
                opt.zero_grad()
                gcn.detach_state()
        opt.step()
        sched.step()
        v = {dom: evaluate(gcn, scorer, val, dom, manifest) for dom in ("knn", "road")}
        history.append({"epoch": epoch + 1, "loss": total / max(steps, 1), "val": v})
        print(json.dumps(history[-1]))

    val_final = {dom: evaluate(gcn, scorer, val, dom, manifest) for dom in ("knn", "road")}
    test_final = {dom: evaluate(gcn, scorer, test, dom, manifest) for dom in ("knn", "road")}
    passing = [dom for dom, m in val_final.items() if passes_gate(m) and not args.quick]
    here = Path(__file__).resolve().parent
    try:
        commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True, cwd=here,
                                         stderr=subprocess.DEVNULL).strip()
        dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], text=True, cwd=here,
                                             stderr=subprocess.DEVNULL).strip())
    except Exception:
        commit, dirty = "uncommitted", None
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    torch.save({"gcn": gcn.state_dict(), "scorer": scorer.state_dict()}, out / "resqnet_scorer.pt")
    manifest = {
        "schema_version": 2,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": commit,
        "git_dirty": dirty,
        "torch_version": torch.__version__,
        "seed": args.seed,
        "quick": bool(args.quick),
        "training": "imitation of the road-distance solve_rounds v2 teacher (slots, synergy, "
                    f"max_rounds={MAX_ROUNDS}; resqnet/training/teacher.py)",
        "domains": passing,
        "validated": bool(passing),
        "gate_rule": "per domain: mean val regret(student) < mean val regret(straight-line solve_rounds v2); "
                     "never validated with --quick",
        "feature_dims": {"gcn_in": GCN_IN_CHANNELS, "gcn_out": GCN_OUT_CHANNELS, "node": NODE_RAW_DIM, "pair": PAIR_DIM, "heads": GCN_HEADS},
        "hyperparams": {"hidden": args.hidden, "epochs": args.epochs, "lr": args.lr, "wd": args.wd, "batch": args.batch,
                        "blend": NEURAL_BLEND, "max_rounds": MAX_ROUNDS, "refresh_neural_each_round": True},
        "data": {"n_train": len(train), "n_val": len(val), "n_test": len(test),
                 "seeds": {"train": describe(args.train_seeds), "val": describe(args.val_seeds),
                           "holdout": describe(args.holdout_seeds)},
                 "reserved_seed_ranges_excluded": RESERVED_SEED_RANGES},
        # "test" = the internal holdout split above, not the reported v2 test seeds.
        "metrics": {"val": val_final, "test": test_final,
                    "val_regret": min((val_final[d]["student_regret"] for d in passing), default=None),
                    "test_regret": min((test_final[d]["student_regret"] for d in passing), default=None)},
        "history": history,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps({"validated": manifest["validated"], "domains": passing, "val": val_final, "test": test_final}, indent=2))


if __name__ == "__main__":
    main()
