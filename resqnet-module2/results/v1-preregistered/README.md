# v1 pre-registered results (frozen)

Produced by `scripts/run_benchmarks_and_ablations.py` on branch `benchmark-eval`
(protocol and retrain in 4c70f56, results committed in e2b275b), test seeds 200-249.
These are the numbers behind the current allocation paper draft. Keep them unchanged.

The neural scorer checkpoint used here is `weights/legacy-v1/resqnet_scorer.pt`, trained with
`scripts/legacy/train_v1.py`.

Known issues to resolve before reporting them again (see the comparison report):
- `exact_optimality_gaps.csv` has one row from seed 15, a tuning seed, not a test seed.
- `weight_sweep.csv` and `imitation_accuracy.csv` have no generating script in git history.
- The bootstrap confidence intervals in the paper draft have no script in the repo yet.

New runs of the script write to `results/` and do not overwrite this folder.
