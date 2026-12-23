"""Train the EvolvingGCN + pairwise transformer scorer by imitation, with a real validation gate.

Previous version: the loss was computed on random tensors unrelated to the model, `validated`
was hard-coded True and the manifest metrics were placeholders. This replaces it.

Setup
  * Scenarios: resqnet.training.scenarios.make_scenario (random road network, units, incidents).
  * Teacher: multi-round Hungarian (solve_rounds) on the analytic score with ROAD distances.
  * Student: GCN over a unit/incident graph + pair scorer, trained with BCE to predict the
    teacher's assignments. Pair features always use STRAIGHT-LINE distance (what the live
    worker has); the graph edges carry road distance ("road" domain) or straight-line ("knn").
  * Metric: regret = (U_teacher - U_policy) / U_teacher, where U = sum of road-distance analytic
    scores of the chosen assignments. Policies: straight-line solve_rounds (baseline) vs
    straight-line solve_rounds blended with the student (NEURAL_BLEND).
  * Gate (per domain): mean val regret of student < baseline. Only passing domains are written
    to manifest["domains"]; NeuralScorer.try_load refuses any other domain, and refuses the
    whole checkpoint when no domain passes (validated = false).

    uv run python train.py                  # full run (CPU, minutes)
    uv run python train.py --quick          # smoke run, never validated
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
from resqnet.core.scoring import analytic_pair_score
from resqnet.core.slots import open_slots, target_team
from resqnet.inference import featurize as F
from resqnet.inference.neural_scorer import NeuralScorer
from resqnet.models.evolve_gcn import EvolvingGCNConv
from resqnet.models.pair_scorer import PairwiseTransformerScorer
from resqnet.training.scenarios import make_scenario

NEURAL_BLEND = 0.3
UNREACHABLE_KM = 50.0


def get_args():
    p = argparse.ArgumentParser()
    p.add_argument("--n-train", type=int, default=1500)
    p.add_argument("--n-val", type=int, default=200)
    p.add_argument("--n-test", type=int, default=200)
    p.add_argument("--epochs", type=int, default=12)
    p.add_argument("--batch", type=int, default=16)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--wd", type=float, default=1e-4)
    p.add_argument("--hidden", type=int, default=64)
    p.add_argument("--seed", type=int, default=1337)
    p.add_argument("--out", type=str, default="weights")
    p.add_argument("--quick", action="store_true")
    return p.parse_args()


def build(seed):
    sc = make_scenario(seed, "road")
    G = sc["graph"]
    units = [{"id": k + 1, "agency": u["agency"], "role": F.AGENCY_ROLE[u["agency"]], "node": u["node"]}
             for k, u in enumerate(sc["units"])]
    incidents = [{"id": k + 1, "type": "natural_disaster" if i["type"] == "disaster" else i["type"],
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
    teacher = run_policy(units, incidents, road)
    y = torch.zeros((U, I))
    idx_u = {u["id"]: k for k, u in enumerate(units)}
    idx_i = {i["id"]: k for k, i in enumerate(incidents)}
    for m in teacher:
        y[idx_u[m["personnel"]["id"]], idx_i[m["incident"]["id"]]] = 1.0
    return {"units": units, "incidents": incidents, "road": road, "sl": sl, "open": opn, "y": y,
            "teacher_util": utility(teacher, units, incidents, road)}


def score_fn_for(dist, units, incidents):
    iu = {u["id"]: k for k, u in enumerate(units)}
    ii = {i["id"]: k for k, i in enumerate(incidents)}

    def fn(person, incident, _present):
        return analytic_pair_score(float(dist[iu[person["id"]], ii[incident["id"]]]), person["role"],
                                   incident["type"], incident["severity"])

    return fn


def run_policy(units, incidents, dist, neural=None, emb=None, max_rounds=3):
    return solve_rounds([dict(i) for i in incidents], [dict(u) for u in units], score_fn_for(dist, units, incidents),
                        max_rounds=max_rounds, neural_scorer=neural, gcn_embeddings=emb, pair_dist_km=dist,
                        neural_blend=NEURAL_BLEND)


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
    return {"baseline_regret": statistics.mean(base), "student_regret": statistics.mean(stud), "n": len(base)}


def main():
    args = get_args()
    if args.quick:
        args.n_train, args.n_val, args.n_test, args.epochs = 64, 16, 16, 1
    torch.manual_seed(args.seed)
    random.seed(args.seed)
    t0 = time.time()
    train = [build(args.seed * 10_000 + i) for i in range(args.n_train)]
    val = [build(args.seed * 10_000 + 500_000 + i) for i in range(args.n_val)]
    test = [build(args.seed * 10_000 + 900_000 + i) for i in range(args.n_test)]
    print(f"built {len(train)}/{len(val)}/{len(test)} scenarios in {time.time() - t0:.0f}s")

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
    passing = [dom for dom, m in val_final.items() if m["student_regret"] < m["baseline_regret"] and not args.quick]
    try:
        commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        commit = "uncommitted"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    torch.save({"gcn": gcn.state_dict(), "scorer": scorer.state_dict()}, out / "resqnet_scorer.pt")
    manifest = {
        "schema_version": 2,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": commit,
        "torch_version": torch.__version__,
        "seed": args.seed,
        "training": "imitation of road-distance multi-round Hungarian teacher (train.py)",
        "domains": passing,
        "validated": bool(passing),
        "gate_rule": "per domain: mean val regret(student) < mean val regret(straight-line solve_rounds)",
        "feature_dims": {"gcn_in": GCN_IN_CHANNELS, "gcn_out": GCN_OUT_CHANNELS, "node": NODE_RAW_DIM, "pair": PAIR_DIM, "heads": GCN_HEADS},
        "hyperparams": {"hidden": args.hidden, "epochs": args.epochs, "lr": args.lr, "batch": args.batch, "blend": NEURAL_BLEND},
        "data": {"n_train": args.n_train, "n_val": args.n_val, "n_test": args.n_test},
        "metrics": {"val": val_final, "test": test_final,
                    "val_regret": min((val_final[d]["student_regret"] for d in passing), default=None),
                    "test_regret": min((test_final[d]["student_regret"] for d in passing), default=None)},
        "history": history,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps({"validated": manifest["validated"], "domains": passing, "val": val_final, "test": test_final}, indent=2))


if __name__ == "__main__":
    main()
