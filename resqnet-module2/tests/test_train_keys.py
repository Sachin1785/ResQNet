""""disaster" (canonical feature type) and "natural_disaster" (DB / affinity key) must behave the same
in scoring, slots, the teacher, the featurizer and train.py (spec s.2, canonical_affinity_key)."""
import importlib.util
from pathlib import Path

import numpy as np
import pytest

from resqnet.core.scoring import (
    ROLE_AFFINITY,
    ROLE_BASE_NONMATCH,
    analytic_pair_score,
    canonical_affinity_key,
    role_affinity_score,
)
from resqnet.core.slots import AGENCY_REQUIREMENTS, target_team

ROLES = ["Fire Fighter", "Paramedic", "Police Officer", "Doctor", "Volunteer"]
SEVS = ["low", "medium", "high", "critical"]
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("t", ["disaster", "natural_disaster", "Natural_Disaster", " DISASTER ", "earthquake", "flood"])
def test_disaster_spellings_map_to_one_key(t):
    assert canonical_affinity_key(t) == "natural_disaster"


def test_known_and_unknown_keys():
    for k in ROLE_AFFINITY:
        assert canonical_affinity_key(k) == k
        assert k in AGENCY_REQUIREMENTS
    assert canonical_affinity_key(None) == "other"
    assert canonical_affinity_key("something-new") == "other"


@pytest.mark.parametrize("role", ROLES)
def test_role_affinity_identical(role):
    assert role_affinity_score(role, "disaster") == role_affinity_score(role, "natural_disaster")


def test_disaster_actually_gets_the_natural_disaster_affinity():
    # before the fix "disaster" had no affinity list, so every role scored ROLE_BASE_NONMATCH
    assert role_affinity_score("Fire Fighter", "disaster") > ROLE_BASE_NONMATCH


@pytest.mark.parametrize("sev", SEVS)
@pytest.mark.parametrize("role", ROLES)
def test_analytic_score_identical(role, sev):
    for d in (0.0, 1.3, 7.5):
        assert analytic_pair_score(d, role, "disaster", sev) == analytic_pair_score(d, role, "natural_disaster", sev)


@pytest.mark.parametrize("sev", SEVS)
def test_target_team_identical(sev):
    assert target_team("disaster", sev) == target_team("natural_disaster", sev) == AGENCY_REQUIREMENTS["natural_disaster"][sev]


def _teacher_inputs(itype):
    rng = np.random.default_rng(3)
    units = [{"id": k + 1, "agency": k % 3, "role": ["Police Officer", "Fire Fighter", "Paramedic"][k % 3]} for k in range(9)]
    incidents = [{"id": 10 + k, "type": itype if k % 2 == 0 else "fire", "severity": SEVS[k % 4], "assigned_agencies": []}
                 for k in range(4)]
    dist = rng.uniform(0.2, 9.0, size=(len(units), len(incidents)))
    return units, incidents, dist


def test_teacher_assignments_and_scores_identical():
    from resqnet.training.teacher import teacher_matches

    def sig(matches):
        return [(m["round"], m["personnel"]["id"], m["incident"]["id"], round(m["score"], 7)) for m in matches]

    a = teacher_matches(*_teacher_inputs("disaster"))
    b = teacher_matches(*_teacher_inputs("natural_disaster"))
    assert sig(a) == sig(b)
    assert a  # non-trivial


def test_teacher_costs_identical():
    pytest.importorskip("torch")
    nx = pytest.importorskip("networkx")
    from resqnet.training.teacher import get_teacher_costs

    G = nx.DiGraph()
    for u, v, w in [(0, 1, 1.0), (1, 2, 2.5), (2, 3, 0.7), (0, 3, 6.0)]:
        G.add_edge(u, v, length=w)
        G.add_edge(v, u, length=w)
    units = [{"node": 0, "agency": 0}, {"node": 2, "agency": 1}, {"node": 3, "agency": 2}]

    def costs(t):
        sc = {"graph": G, "units": units, "incidents": [{"node": 1, "type": t, "severity": "high"}]}
        return get_teacher_costs(sc)

    (ca, ma), (cb, mb) = costs("disaster"), costs("natural_disaster")
    assert (ca == cb).all() and (ma == mb).all()


def test_featurize_treats_both_the_same():
    torch = pytest.importorskip("torch")
    from resqnet.core.features import INCIDENT_TYPES
    from resqnet.inference import featurize as F

    assert F.canon_type("disaster") == F.canon_type("natural_disaster") == "disaster"
    open_ = {1: {0: 1, 1: 1, 2: 1}}
    a = F.incident_attr({"id": 1, "type": "disaster", "severity": "high"}, open_[1])
    b = F.incident_attr({"id": 1, "type": "natural_disaster", "severity": "high"}, open_[1])
    assert a == b
    assert a[2 + INCIDENT_TYPES.index("disaster")] == 1.0

    units = [{"id": 1, "agency": 0}, {"id": 2, "agency": 1}, {"id": 3, "agency": 2}]
    dist = torch.tensor([[1.0], [2.0], [3.0]])
    pa = F.pair_features(units, [{"id": 1, "type": "disaster", "severity": "high"}], dist, open_, {})
    pb = F.pair_features(units, [{"id": 1, "type": "natural_disaster", "severity": "high"}], dist, open_, {})
    assert torch.equal(pa, pb)


def _load_train():
    pytest.importorskip("torch")
    pytest.importorskip("torch_geometric")
    spec = importlib.util.spec_from_file_location("resqnet_train_script", ROOT / "train.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_train_seed_ranges_avoid_reported_test_seeds():
    train = _load_train()
    assert train.seed_range("0-199") == list(range(200))
    defaults = {"train": train.seed_range(train.DEFAULT_TRAIN_SEEDS),
                "val": train.seed_range(train.DEFAULT_VAL_SEEDS),
                "holdout": train.seed_range(train.DEFAULT_HOLDOUT_SEEDS)}
    train.check_seeds(defaults)  # no exception
    assert defaults["val"] == list(range(200))
    for bad in ("200-210", "1000-1001", "1999"):
        with pytest.raises(SystemExit):
            train.check_seeds({"train": train.seed_range(bad), "val": [0]})
    with pytest.raises(SystemExit):
        train.check_seeds({"train": [5, 6], "val": [6, 7]})  # overlap


def test_train_build_uses_the_canonical_key():
    train = _load_train()
    d = train.build(0)
    assert all(i["type"] in ROLE_AFFINITY for i in d["incidents"])
    assert "disaster" not in {i["type"] for i in d["incidents"]}
