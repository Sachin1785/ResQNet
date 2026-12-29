# Allocation experiments v2: contract between the fixes and the experiment code

This document fixes the interfaces so the allocator fixes (`resqnet-module2/resqnet/core`, owned by A1)
and the experiment pipeline (`resqnet-module2/experiments` and `resqnet-module2/resqnet/eval`, owned by
A2) can be written at the same time. The v1 pre-registered evaluation
(`scripts/run_benchmarks_and_ablations.py`, `results/v1-preregistered/`) stays frozen and untouched.

## 1. File ownership

| Path | Owner | Notes |
|---|---|---|
| `resqnet/core/dispatch_rounds.py`, `resqnet/core/scoring.py`, `resqnet/core/slots.py`, `resqnet/core/synergy.py` | A1 | |
| `resqnet/middle_loop/` (MCFP, guidance) | A1 | |
| `resqnet/inference/`, `train.py`, `resqnet/training/` | A1 | |
| `tests/test_dispatch_invariants.py`, `tests/test_mcfp_guidance.py`, `tests/test_train_keys.py` | A1 | new |
| `resqnet/eval/` (new package: metrics, baselines, exact MIP, scenario suites) | A2 | |
| `experiments/` (runner, YAML configs, analysis, LaTeX/figures) | A2 | |
| `tests/test_eval_metrics.py`, `tests/test_baselines.py`, `tests/test_exact_mip.py` | A2 | new |
| `pyproject.toml` | A2 adds deps (`pyyaml`, `matplotlib`, `highspy` if needed); A1 must not edit it | |
| `/research/stats.py` (repo root) | shared, already written; do not change signatures | |

## 2. `solve_rounds` v2 interface (A1 implements, A2 calls)

```python
solve_rounds(
    incidents, personnel, score_fn,
    max_rounds=MAX_ROUNDS,
    neural_scorer=None, gcn_embeddings=None,
    strategic_controller=None, mcfp_flows=None,
    pair_dist_km=None, neural_blend=0.3,
    *,
    use_slots: bool = True,          # False: every incident has one generic open slot (one-to-one)
    use_synergy: bool = True,        # False: marginal synergy multiplier fixed at 1.0
    mcfp_guidance: bool = False,     # True: apply regional quotas from mcfp_flows (section 3)
    personnel_regions=None, incident_regions=None,   # lists of region ids, required if mcfp_guidance
    refresh_neural_each_round: bool = True,
) -> list[dict]   # unchanged: [{"personnel": p, "incident": inc, "score": float, "round": r}, ...]
```

Existing callers (backend worker, visualizer, `scripts/benchmark_allocation.py`) keep working with the
defaults. Behaviour fixes A1 must make:
- `max_s` (or any normaliser) computed once per round from the unmodified score matrix before any masking.
- Neural scores recomputed each round for the remaining personnel and open slots when
  `refresh_neural_each_round` is true.
- Incident type keys: the canonical type `disaster` and the DB/affinity key `natural_disaster` must map to
  the same role affinity everywhere (scoring, teacher, featurize, train). Add one helper
  `canonical_affinity_key(type)` in `core/scoring.py` and use it.

## 3. MCFP guidance (A1)

`HighLevelPlanner.solve_mcfp(supplies, demands, costs)` gives flows `f[r_from][r_to]` (units of each region
sent to each region). With `mcfp_guidance=True`, `solve_rounds` turns flows into quotas
`q[r_from][r_to] = round(f)` and, inside each round, multiplies the score of a pair (unit in region a,
incident in region b) by `(1 + QUOTA_BONUS)` while `used[a][b] < q[a][b]`, and by `1 / (1 + STRATEGIC_PENALTY)`
once the quota is used up or if `q[a][b] == 0` for `a != b`. Defaults `QUOTA_BONUS = 0.2`,
`STRATEGIC_PENALTY = 2.0` (the existing `MARLController` values, now in `middle_loop/guidance.py`).
`MARLController.apply_strategic_guidance` either becomes a thin wrapper over this or is removed; the name
"MARL" must not be used for it in new code or docs.

Regions for experiments: A2 partitions the scenario area into a `GRID_SIZE x GRID_SIZE` grid (default 3).

## 4. Metrics (A2, `resqnet/eval/metrics.py`)

Inputs: scenario, assignment (list of `(unit_idx, inc_idx)`), distance matrix, decay rate λ.
Per incident `i`: utility `u_i` from `resqnet.core.utility.calculate_utility` (as in v1), demand `D_i`,
fulfilment `f_i = u_i / D_i`.

- `E = sum(u_i) / sum(D_i)` (efficiency, unchanged).
- `S = (number of incidents with at least one unit) / I` (coverage).
- `G` = Gini of `f` over all incidents; **if `sum(f) == 0`, `G = 1`** (no service is maximally unequal; v1
  set it to 0, which let an empty assignment score J = 0.40).
- `min_f = min_i f_i`.
- `J = 0.4 * E + 0.4 * (1 - G) * S + 0.2 * min_f`. An empty assignment gives `J = 0`.
- Also: `slot_fill` (filled team slots / required slots), `unserved_critical` (critical incidents with no
  unit), mean and p90 response distance and time (agency speeds from `core/utility.py`), share of responses
  over 8 min, `units_used`, `runtime_ms`.
- One-to-one methods are compared on the same metrics; methods that may assign several units per incident
  are marked `multi_unit=True` in the results.

## 5. Methods (A2, `resqnet/eval/baselines.py`)

| key | Description |
|---|---|
| `resqnet` | `solve_rounds` v2 defaults (slots, synergy, rounds, no neural, no MCFP) |
| `resqnet_mcfp` | + `mcfp_guidance=True` |
| `resqnet_neural` | + neural scorer from `weights/` if `manifest.json` validates the domain, else skipped and logged |
| `greedy_nearest` | each incident in severity order takes the nearest free unit of a required agency, until slots are full |
| `hungarian_distance` | one-to-one Hungarian on distance only |
| `teacher_hungarian` | one-to-one Hungarian on the analytic score |
| `round_robin` | one-to-one: incidents in arrival order take the next free unit in a fixed rotation |
| `greedy_delta_j` | adds the (unit, incident) pair with the largest J gain until no gain (uses fixed J) |
| `exact_mip` | small instances only (`U*I <= 400`): maximise the same objective `solve_rounds` optimises over all rounds (sum of pair scores with slot capacities, one incident per unit) with HiGHS via `scipy.optimize.milp`; report the optimality gap of every method on these instances |

## 6. Experiments (A2, `experiments/configs/*.yaml`)

Seeds: tuning 0-199 (never reported), v1 test 200-249 (frozen), **v2 test 1000-1999**.

| id | What | Sizes / sweep |
|---|---|---|
| `main` | all methods | U x I in {20x10, 50x30, 100x60, 150x150}, 1000 seeds split evenly across sizes |
| `ablation` | resqnet with use_slots, use_synergy, max_rounds in {1,2,3}, mcfp on/off, neural on/off, λ = 0 | 50x30, 200 seeds |
| `sensitivity_lambda` | λ in {0.0202, 0.0513, 0.1054} | 50x30, 200 seeds |
| `sensitivity_weights` | (W_DIST, W_ROLE, W_SEV) over a simplex grid step 0.1 | 50x30, 100 seeds |
| `road_closures` | close 0, 10, 20, 30 % of edges (`apply_road_closures`) | 50x30, 200 seeds |
| `surge` | regional imbalance: 70 % of incidents in one grid cell; MCFP on vs off | 100x60, 200 seeds |
| `scaling` | runtime vs size, U = I in {10, 25, 50, 100, 200, 400} | 20 seeds each |
| `optimality_gap` | all methods + exact_mip | U*I <= 400, 200 seeds |
| `neural` | retrained scorer (fixed train.py) vs teacher vs v1 legacy scorer | 50x30, 200 seeds |

## 7. Output format

Every run appends rows to `results/paper-allocation/<experiment>/raw.csv` in long format:
`experiment, config_hash, scenario_size, sweep, seed, method, metric, value` (`sweep` is the sweep-point label, empty when the experiment has no sweep; rows are paired by seed within the same size and sweep).
`experiments/analyze.py` reads raw CSVs and uses `/research/stats.py` to produce `summary.csv`
(mean, std, 95 % bootstrap CI per method/metric), `tests.csv` (paired Wilcoxon vs the reference method,
Holm-corrected, rank-biserial r, win/tie/loss), LaTeX tables in `tables/*.tex` and figures in `figures/*.pdf`.
Each experiment directory also gets `run_info.json` (git commit, config, package versions, start/end time).
