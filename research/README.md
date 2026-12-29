# research/

Shared statistics for both papers. `stats.py` takes long-format results
(`seed, method, metric, value`, plus grouping columns) and gives bootstrap CIs, paired Wilcoxon tests
with Holm correction, rank-biserial effect sizes, win/tie/loss counts and booktabs LaTeX tables.

Used by `resqnet-module2/experiments/analyze.py` (allocation) and `sim/mesh/analyze.py` (mesh).

```
uv run --project research --extra test pytest research/test_stats.py -q
```
