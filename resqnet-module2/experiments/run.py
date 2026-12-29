"""Run one allocation experiment (v2) and append long-format rows to results/paper-allocation/<experiment>/raw.csv.

    python experiments/run.py --config experiments/configs/main.yaml [--seeds 1000-1099] [--workers N] [--resume]

Run from resqnet-module2/ (e.g. `uv run python experiments/run.py ...`). Seeds must lie in 1000-1999.
See experiments/README.md for every experiment, runtimes and outputs.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODULE_ROOT = HERE.parent             # resqnet-module2/
REPO_ROOT = MODULE_ROOT.parent
for p in (str(MODULE_ROOT), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

DEFAULT_OUT = REPO_ROOT / "results" / "paper-allocation"


def main(argv=None):
    from resqnet.eval.config import load_config
    from resqnet.eval.runner import run_experiment

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True, help="experiments/configs/<id>.yaml")
    ap.add_argument("--seeds", default=None, help="override the config's seeds, e.g. 1000-1099 (must stay in 1000-1999)")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1),
                    help="worker processes (0 = run in this process, no timeout)")
    ap.add_argument("--resume", action="store_true", help="continue an existing raw.csv, skipping finished tasks")
    ap.add_argument("--retry-timeouts", action="store_true", help="on resume, also rerun tasks that timed out")
    ap.add_argument("--max-errors", type=int, default=20, help="abort after this many task errors")
    ap.add_argument("--out-root", default=str(DEFAULT_OUT), help=f"default {DEFAULT_OUT}")
    ap.add_argument("--dry-run", action="store_true", help="print the task count and exit")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config, seeds_override=args.seeds)
    rec = cfg.get("recommended_workers")
    if rec is not None and args.workers != rec:
        print(f"NOTE: {cfg['experiment']} recommends --workers {rec} (runtime measurements are distorted by "
              f"parallel load); running with {args.workers}.")
    run_experiment(cfg, Path(args.out_root), workers=args.workers, resume=args.resume,
                   retry_timeouts=args.retry_timeouts, max_errors=args.max_errors, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
