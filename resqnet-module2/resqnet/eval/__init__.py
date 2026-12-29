"""Allocation experiments v2 (paper pipeline).

Contract: docs/research/ALLOCATION_EXPERIMENTS_SPEC.md (repo root).

    scenarios   seeded scenario suites with explicit U x I sizes, road closures, surge, regions, MCFP inputs
    pair_score  the analytic pair score with explicit weights (same score solve_rounds is given)
    metrics     E, S, G, min_f, J (fixed Gini) and the operational metrics of spec section 4
    baselines   every method of spec section 5 behind one signature: fn(scenario, **params) -> (assignment, meta)
    exact_mip   exact slot-capacity optimum with HiGHS (scipy.optimize.milp) and the matching objective
    config      YAML loader (seed guard 1000-1999), sweep expansion, config hash
    runner      task execution, worker pool with per-task timeout, raw.csv writer

Everything here except the resqnet_* / legacy methods is torch-free, so the metric and baseline tests
run without torch. This package is unrelated to the older `resqnet.evaluation` package.
"""
