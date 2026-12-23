"""Dispatch through the real ResQNet module2 allocator (multi-round Hungarian + neural scorer).

Skipped unless torch / torch_geometric are importable, i.e. run it from module2's environment:

    cd backend && ../resqnet-module2/.venv/Scripts/python -m pytest tests/test_worker_module2.py
"""
import json
import os

import pytest

pytest.importorskip("torch")
pytest.importorskip("torch_geometric")

from database import db  # noqa: E402
from tests.conftest import MUMBAI, query, report, set_personnel_location  # noqa: E402


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.delenv("RESQNET_DISABLE_MODULE2", raising=False)
    from ai_dispatch_worker import AIDispatchWorker

    w = AIDispatchWorker(start_strategic=False, use_module2=True)
    assert w.m2 is not None, "module2 stack failed to import"
    return w


def test_neural_scorer_follows_the_training_gate(worker):
    """The scorer loads only for a domain train.py validated (manifest "domains").

    F-08: the worker used to ask for domain "knn" while the manifest listed "mixed", so it never
    loaded. The domain plumbing is fixed, and the shipped checkpoint now comes from a real training
    run whose gate failed, so loading must be refused.
    """
    manifest = json.load(open(os.path.join(os.path.dirname(__file__), "..", "..", "resqnet-module2", "weights", "manifest.json")))
    expected = manifest.get("validated") and "knn" in manifest.get("domains", [])
    assert (worker.neural is not None) == bool(expected)


def test_module2_dispatch_respects_trust_and_slots(worker, client, headers):
    for i, p in enumerate(query("SELECT id FROM personnel")):
        set_personnel_location(p["id"], MUMBAI[0] + 0.01 * (i + 1), MUMBAI[1])
    critical = report(client, headers("user1"), type="medical", severity="critical").get_json()["incident_id"]
    pending = report(client, headers("citizen"), type="fire", severity="high", lat=19.2).get_json()["incident_id"]
    n = worker.run_cycle()
    rows = query("SELECT incident_id, personnel_id, decision_layer FROM assignments")
    assert n == len(rows) >= 1
    assert {r["incident_id"] for r in rows} == {critical}  # the pending citizen report is not dispatched
    assert all(r["decision_layer"] == "resqnet-mwm" for r in rows)
    meta = json.loads(query("SELECT metadata FROM incident_timeline WHERE event_type = 'ai_dispatch' LIMIT 1")[0]["metadata"])
    assert {"round", "marginal_synergy", "neural_term", "dist_km"} <= set(meta)
    # A second cycle must not over-fill the slots.
    worker.run_cycle()
    assert len(query("SELECT * FROM assignments WHERE incident_id = ?", (critical,))) <= 2
    assert pending not in {r["incident_id"] for r in query("SELECT incident_id FROM assignments")}


def test_module2_never_resends_declined_unit(worker, client, headers):
    for i, p in enumerate(query("SELECT id FROM personnel")):
        set_personnel_location(p["id"], MUMBAI[0] + 0.01 * (i + 1), MUMBAI[1])
    report(client, headers("user1"), type="fire", severity="medium")
    assert worker.run_cycle() == 1
    a = query("SELECT * FROM assignments")[0]
    with db() as conn:
        from services import assignments

        conn.execute("BEGIN IMMEDIATE")
        assignments.transition(conn, a["id"], "declined")
        conn.commit()
    worker.run_cycle()
    later = query("SELECT personnel_id FROM assignments WHERE id > ?", (a["id"],))
    assert all(r["personnel_id"] != a["personnel_id"] for r in later)


