# Allocation experiments v2 (paper pipeline)

Contract: [`docs/research/ALLOCATION_EXPERIMENTS_SPEC.md`](../../docs/research/ALLOCATION_EXPERIMENTS_SPEC.md).
Code: `resqnet/eval/` (scenarios, metrics, methods, exact MIP, config, runner) and this directory (CLI, configs,
analysis, figures). The v1 pre-registered pipeline (`scripts/run_benchmarks_and_ablations.py`,
`results/v1-preregistered/`) is frozen and not used here.

**Results: pending (see GUIDE.md).** No number in this file is a result.

## Requirements

* The allocator fixes (spec sections 2-3): `solve_rounds` must accept the v2 keyword arguments
  (`use_slots`, `use_synergy`, `mcfp_guidance`, `personnel_regions`, `incident_regions`,
  `refresh_neural_each_round`). Without them every `resqnet*` task fails with a clear error naming the
  missing arguments.
* Dependencies from `pyproject.toml` (this pipeline adds `pyyaml` and `matplotlib`; the exact MIP uses
  `scipy.optimize.milp`, i.e. HiGHS, already in scipy). Re-lock with `uv lock` on the test machine.
* `resqnet_neural` needs `weights/resqnet_scorer.pt` and a `weights/manifest.json` that lists the domain
  (`road` by default) and `validated: true`. Otherwise every `resqnet_neural` task is **skipped** and
  the reason is printed once and written to `skipped.csv`; it is never replaced by another method.

## Commands (run from `resqnet-module2/`)

```bash
# tests of this pipeline (torch-free parts run anywhere; resqnet_* tests need torch)
uv run pytest tests/test_eval_metrics.py tests/test_baselines.py tests/test_exact_mip.py -q

# smoke run: every method, tiny sizes, 3 seeds (a pipeline check, not a result)
uv run python experiments/run.py --config experiments/configs/smoke.yaml --workers 4
uv run python experiments/analyze.py --experiment smoke
uv run python experiments/plots.py --experiment smoke

# full experiments
uv run python experiments/run.py --config experiments/configs/main.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/ablation.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/sensitivity_lambda.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/sensitivity_weights.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/road_closures.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/surge.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/optimality_gap.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/neural.yaml --workers 8
uv run python experiments/run.py --config experiments/configs/scaling.yaml --workers 1   # runtimes: 1 worker

# analysis and figures for everything that has a raw.csv
uv run python experiments/analyze.py --all
uv run python experiments/plots.py --all
```

Useful flags of `run.py`:
`--seeds 1000-1049` (override, still restricted to 1000-1999; with `seed_assignment: split` this changes the
config hash, so it writes to a fresh directory only), `--resume` (continue after an interruption; finished
(size, sweep, seed, method) tasks are skipped), `--retry-timeouts`, `--workers 0` (in-process, no timeout,
for debugging), `--dry-run` (print the task count), `--out-root DIR`.

Without `--resume`, `run.py` refuses to touch an existing `raw.csv`. If the config changes, its hash changes
and `run.py` refuses to append to rows from the old hash: move the old directory away.

## Experiments

| id | What it tests | Paper claim it supports | Tasks | Runtime estimate* |
|---|---|---|---|---|
| `smoke` | every method incl. exact MIP and legacy v1, 10x6 and 20x10, closures 0/0.2 informed/stale | none (pipeline check) | 288 | 1-3 min |
| `main` | all 8 methods, 20x10, 50x30, 100x60, 150x150, 250 seeds per size | C1: ResQNet vs baselines on J, slot fill, critical coverage, at a measured distance cost | 8,000 | 0.5-2 h with 8 workers (150x150 dominates) |
| `ablation` | resqnet with slots off, synergy off, 1/2 rounds, MCFP on, neural on; evaluator with lambda = 0 | C2: contribution (or null effect) of each component | 1,600 | 5-15 min |
| `sensitivity_lambda` | lambda in {0.0202, 0.0513, 0.1054}; greedy_delta_j re-optimised per lambda | C3: ranking robust to the decay rate | 4,200 | 5-15 min |
| `sensitivity_weights` | (W_DIST, W_ROLE, W_SEV) on the 0.1 simplex (66 points), resqnet and teacher_hungarian | C3: dependence on the hand-set score weights | 13,200 | 10-30 min |
| `road_closures` | 0/10/20/30 % of directed edges closed (nested), informed vs stale map | C4: degradation under road damage and stale maps | 11,200 | 10-30 min |
| `surge` | 70 % of incidents in one grid cell vs uniform, 100x60 | C5: does MCFP regional guidance help under imbalance | 2,000 | 10-30 min |
| `scaling` | U = I in {10, 25, 50, 100, 200, 400}, 20 seeds | C6: runtime growth (log-log) | 960 | 0.5-2 h with 1 worker (400x400 dominates) |
| `optimality_gap` | U*I <= 400, all methods + exact_mip + exact_mip_syn | C7: gap to the exact optimum of the slot objective | 2,000 | 5-15 min |
| `neural` | teacher (resqnet), retrained scorer (gated, road and kNN domains), the same scorer ungated, v1 legacy scorer, teacher_hungarian | C8: does the learned scorer add anything over its teacher | 1,200 | 5-20 min |

\* Estimates from operation counts, not measured: nothing in this pipeline has been run yet. Each task has a
timeout (`timeout_s` in the YAML, 300-1800 s); a timed-out task is logged in `skipped.csv` and not retried
unless `--retry-timeouts`. `solve_rounds` builds its score and synergy matrices in Python loops, so the 150x150 and 400x400 resqnet tasks (especially with the neural scorer) are the slow ones.

Seeds: tuning 0-199 (never reported), v1 test 200-249 (frozen), **v2 test 1000-1999** (the only range the
config loader accepts). Each scenario is generated from `SeedSequence([SUITE_SALT, seed, U, I])`, so the same
integer seed at a different size is a different, independent scenario, and nothing overlaps with the streams
`train.py` uses.

## Methods (spec section 5)

| key | multi_unit | Description |
|---|---|---|
| `resqnet` | yes | `solve_rounds` v2 defaults: team slots, synergy, `max_rounds=3` (set explicitly; `RESQNET_MAX_ROUNDS` has no effect), analytic score on road km |
| `resqnet_mcfp` | yes | + `mcfp_guidance=True`, flows from `HighLevelPlanner(9).solve_mcfp(supplies=units per cell, demands=team slots per cell, costs=road km between cell representatives)` |
| `resqnet_neural` | yes | + neural scorer (gated); GCN graph distances road (`domain: road`) or straight-line (`domain: knn`), pair features straight-line, as in `train.py` |
| `resqnet_neural_ungated` | yes | same checkpoint, loaded even if the gate failed; `neural_gate_passed` is recorded (neural experiment only) |
| `greedy_nearest` | yes | incidents by severity (ties: arrival) take the nearest free unit of each required agency until their slots are full |
| `hungarian_distance` | no | one-to-one Hungarian on road km |
| `teacher_hungarian` | no | one-to-one Hungarian on the analytic score |
| `round_robin` | no | strictly one-to-one: incidents in arrival order take the next free unit of a fixed rotation (unit list order) |
| `greedy_delta_j` | yes | adds the (free unit, incident) pair with the largest gain in the fixed J until no pair gains (exact incremental J) |
| `exact_mip` | yes | HiGHS optimum of the linear slot objective, U*I <= 400 |
| `exact_mip_syn` | yes | HiGHS optimum of the synergy-weighted slot objective (exact linearisation), U*I <= 400 |
| `legacy_v1_neural` | no | frozen v1 pipeline (`weights/legacy-v1`, v1 features, Hungarian on 0.5 P + 0.5 sigmoid) |

### Which objective the exact MIP is optimal for

`solve_rounds` is a heuristic for: *maximise the sum of pair scores of units that fill a required team slot,
each unit at most one incident, at most `slots_i[a]` units of agency `a` at incident `i`*. Its own running total
also depends on the order of rounds (marginal synergy; mismatched units are infeasible since v2), so it is not a function
of the final assignment. `exact_mip` maximises exactly the slot objective above (units beyond capacity or of an
agency the team does not need earn nothing). `exact_mip_syn` maximises the same with each incident's sum
multiplied by the synergy tier of the number of agencies present (1, 1, 1.10, 1.15). Both use the
pre-registered score weights on the distances the methods see. Every method's assignment is scored with the same
two functions (`slot_objective`, `slot_objective_syn` in raw.csv), so OPT >= value for every method and the gap
`100 (OPT - value) / OPT` is >= 0 when HiGHS proves optimality (`mip_status` 0; other solves are excluded from
gaps and counted in `sanity.json`). **The MIP does not optimise J**; J of its assignment is reported like any method.

## Metrics (spec section 4)

`J = 0.4 E + 0.4 (1 - G) S + 0.2 min_f` with `G = 1` when nothing is served, so the empty plan scores
`J = 0` (v1 gave it 0.40, which made Greedy-dJ return near-empty plans). Also `E, S, G, min_f, slot_fill,
unserved_critical, dist_mean, dist_p90, time_mean, time_p90, over_8min_share, units_used, n_pairs,
unreachable_pairs, max_units_per_incident, slot_objective, slot_objective_syn, multi_unit, runtime_ms`, and
method extras (`rounds_used`, `mcfp_cross_region_flow`, `neural_gate_passed`, `mip_status`, `mip_objective`,
`greedy_J_internal`). Metrics always use the real (post-closure) road distances and the pre-registered weights.
Utility is a numpy port of `core/utility.calculate_utility`, checked against it in the tests.

Scenario distributions (agency mix, incident types, severities, demand, graph, surge, closures, regions) are
documented at the top of `resqnet/eval/scenarios.py`.

## Output files

`results/paper-allocation/<experiment>/` (repo root; created on first run, never committed):

| file | content |
|---|---|
| `raw.csv` | long format: `experiment, config_hash, scenario_size, sweep, seed, method, metric, value` (spec section 7 plus `sweep`, the sweep-point label such as `closure_fraction=0.2|closure_info=stale`, empty when there is no sweep) |
| `skipped.csv` | `..., method, kind, reason` for skipped (e.g. neural gate), timed-out and errored tasks |
| `run_info.json` | git commit and dirty flag, full config and hash, Python/platform, package versions, start/end time and counts of every run (resumes append) |
| `summary.csv` | mean, std, median, n, 95 % bootstrap CI per (size, sweep, method, metric) (`research/stats.py`) |
| `tests.csv` | paired Wilcoxon by seed, `resqnet` vs every other method (ablation: vs every variant), per (size, sweep, metric); Holm applied separately to the confirmatory family (`PRIMARY_METRICS` in `analyze.py`: J, slot fill, unserved critical, mean distance, optimality gap) and to all other metrics (exploratory), shown in the `family` column; rank-biserial r; win/tie/loss |
| `tables/*.tex` | booktabs summary and test tables per (size, sweep) group (not for the 66-point weight sweep) |
| `figures/*.pdf` | see `plots.py` docstring: main bars, distance vs J, ablation deltas, lambda and weight sensitivity, closure curves, surge, scaling log-log, optimality gap distribution, neural vs teacher |
| `sanity.json` | automatic checks below |

## Sanity checks before using any number

`analyze.py` prints and stores these; a FAIL means the numbers must not be used until explained.

* `opt_gap_nonnegative`, `opt_gap_syn_nonnegative`: every gap >= 0 (by construction; a negative gap is a bug).
* `mip_all_optimal`: HiGHS proved optimality on every small instance.
* `greedy_delta_j_not_degenerate`: Greedy-dJ never returns an empty plan and its mean G is below 0.99 (the v1
  degeneracy was J = 0.405 with G = 0 from near-empty plans).
* `<method>_one_to_one`: `round_robin`, both Hungarians and `legacy_v1_neural` never send two units to one
  incident (v1 Round-Robin sent every unit and inflated E).
* `J_in_range`: 0 <= J <= 1.
* `balanced_design`: every (size, sweep, method) has the same number of seeds (otherwise a timeout or error
  dropped tasks; check `skipped.csv`).
* `skipped_or_failed`: lists skips (expected for `resqnet_neural` while the manifest does not validate a
  domain) and flags any timeout or error.

Also look at: `resqnet_lambda0` J differs from `resqnet` J only through the survival term (same assignment);
`resqnet_no_slots` has `max_units_per_incident` 1; `resqnet_rounds1` has `rounds_used` 1; in `road_closures`
`unreachable_pairs` grows with the closure fraction and informed and stale coincide at fraction 0.
