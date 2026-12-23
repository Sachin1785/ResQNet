# Neural pair scorer: status

## What was there before (2026-12-03)

* `train.py` computed its loss on random tensors that were not model outputs, so no parameter was
  trained; `validated` was hard-coded `True`; `manifest.json` reported `val_regret: 0.05` and
  `n_train: 64` (the `--quick` path). The shipped `resqnet_scorer.pt` was therefore untrained.
* The worker asked for domain `"knn"` while the manifest listed `"mixed"`, so the scorer never
  loaded (finding F-08). Even if it had, the worker's embedding code called graph methods that do not
  exist and silently returned `None`, so the GNN never contributed to a dispatch.
* `solve_rounds` read cached distances before computing them, so its neural features used 5 km
  for every pair.

## What it is now

* `resqnet/inference/featurize.py`: one featurizer used by training and inference (node features,
  unit/incident bipartite kNN graph, 11 pair features).
* `train.py`: imitation learning. Teacher = multi-round Hungarian on **road** distances
  (`make_scenario` road networks). Student = EvolveGCN + pairwise transformer, BCE on the teacher's
  assignments, pair features on straight-line distance (what the live worker has). Metric =
  utility regret against the teacher, compared with straight-line `solve_rounds`. Gate: per domain,
  student regret < baseline regret. Only passing domains are written to the manifest.
* The worker builds embeddings with the shared featurizer and requests domain `knn`.

## Result of the full run (1,500 train / 200 val / 200 test scenarios, 12 epochs, CPU)

| Split | Domain | Straight-line baseline regret | Student regret |
|---|---|---|---|
| val | knn | 0.057% | 0.196% |
| val | road | 0.057% | 0.169% |
| test | knn | 0.076% | 0.148% |
| test | road | 0.076% | 0.146% |

**Gate failed in both domains, so `validated: false` and the loader refuses the checkpoint.** The
analytic score is dominated by role affinity and severity; road-vs-straight-line distance errors
change the optimal assignment in well under 0.1% of utility, so there is almost nothing for a learned
correction to recover, and the student's noise costs more than it gains.

## What would make it worth enabling

A teacher whose objective the analytic score cannot already express: real travel times (OSRM)
with traffic, unit availability forecasts, or historical outcome data. Until then the honest
description is: "ResQNet dispatch = multi-round Hungarian with team slots and synergy (+ MCFP
regional guidance); a learned scorer is implemented and gated, and currently does not pass its gate."
`MARLController` remains a deterministic penalty heuristic; nothing is learned online.
