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

## Changes with solve_rounds v2 (not yet retrained)

* Teacher: `resqnet/training/teacher.py::teacher_matches`, i.e. `solve_rounds` v2 defaults (team
  slots now hard, marginal synergy, 3 rounds, no neural, no MCFP) on road distances.
* Incident types go through `core.scoring.canonical_affinity_key`. Before, `train.py` renamed scenario
  incidents of type `disaster` by hand, while other paths that read `make_scenario` types directly
  (`training/teacher.py::get_teacher_costs`, the v1 benchmark script) passed `disaster` on, which had no
  role affinity (every role 0.5) and fell back to the `other` team table in `core/slots.target_team`.
* `solve_rounds` recomputes the neural preferences every round for the remaining units and open slots
  (`refresh_neural_each_round=True`) and computes the blend normaliser once per round from the
  unmodified score matrix. The student is evaluated with this fixed blend.
* Seeds: validation uses the spec's tuning range 0-199; training uses 10000-11499 and the internal
  holdout 11500-11699 (`--train-seeds`, `--val-seeds`, `--holdout-seeds`, inclusive `a-b`). The reported
  test ranges 200-249 (v1) and 1000-1999 (v2) are refused for every split. The old run used seeds
  13,370,000 and up.
* `--out-dir` (default `weights/`; `--quick` defaults to `weights/quick/` so a smoke run never
  overwrites the real checkpoint). The manifest records the seed ranges, `git_dirty`, `quick`, and
  only metrics computed in the run; `--quick` is never validated.

    uv run python train.py                       # full run, writes weights/resqnet_scorer.pt + manifest.json
    uv run python train.py --quick               # smoke run into weights/quick/

Result of retraining with v2: pending (see GUIDE.md). The table below is the v1 run and is kept for
the record; it was produced by the previous teacher and seeds.

## Result of the v1 full run (1,500 train / 200 val / 200 test scenarios, 12 epochs, CPU)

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
The regional guidance (`resqnet/middle_loop/guidance.py`, formerly described as `MARLController`) is a
fixed multiplicative quota rule, not multi-agent reinforcement learning; nothing in it is learned.
