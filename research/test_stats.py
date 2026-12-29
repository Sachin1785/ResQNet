import math
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from research.stats import bootstrap_ci, holm, paired_tests, summarize, to_latex_table  # noqa: E402


def _df():
    rows = []
    for s in range(30):
        rows += [{"seed": s, "method": "a", "metric": "m", "value": 1.0 + 0.01 * s},
                 {"seed": s, "method": "b", "metric": "m", "value": 0.5 + 0.01 * s},
                 {"seed": s, "method": "c", "metric": "m", "value": 1.0 + 0.01 * s}]
    return pd.DataFrame(rows)


def test_holm_monotone_and_capped():
    assert holm([0.01, 0.04, 0.03]) == [0.03, 0.06, 0.06]
    assert holm([0.9, 0.9]) == [1.0, 1.0]
    assert math.isnan(holm([float("nan"), 0.01])[0])


def test_bootstrap_contains_mean():
    lo, hi = bootstrap_ci([1, 2, 3, 4, 5])
    assert lo <= 3 <= hi


def test_paired_tests_direction_and_ties():
    t = paired_tests(_df(), reference="a", metric="m").set_index("other")
    assert t.loc["b", "win"] == 30 and t.loc["b", "r_rb"] == 1.0 and t.loc["b", "p_holm"] < 0.001
    assert t.loc["c", "tie"] == 30 and t.loc["c", "p_raw"] == 1.0


def test_latex_bolds_best():
    tex = to_latex_table(summarize(_df()), ["m"])
    assert r"\textbf{" in tex and "booktabs" not in tex
