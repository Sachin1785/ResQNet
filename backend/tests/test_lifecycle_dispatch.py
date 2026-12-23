"""Assignment lifecycle, manual assign conflicts, trust gating and no re-dispatch loop."""
from ai_dispatch_worker import AIDispatchWorker
from database import db
from dispatch.fallback import GreedyFallbackAllocator
from dispatch.slots import AGENCY_REQUIREMENTS
from services import realtime
from tests.conftest import MUMBAI, query, report, set_personnel_location


def worker():
    return AIDispatchWorker(start_strategic=False, use_module2=False)


def pid(tokens, name):
    return tokens[name]["user"]["personnel_id"]


def place_all_units():
    for i, p in enumerate(query("SELECT id FROM personnel")):
        set_personnel_location(p["id"], MUMBAI[0] + 0.01 * (i + 1), MUMBAI[1])


def test_slot_table_matches_module2():
    import importlib.util
    import os
    import sys

    path = os.path.join(os.path.dirname(__file__), "..", "..", "resqnet-module2", "resqnet", "core", "slots.py")
    spec = importlib.util.spec_from_file_location("m2slots", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.AGENCY_REQUIREMENTS == AGENCY_REQUIREMENTS
    assert "m2slots" not in sys.modules or True


def test_manual_assign_full_lifecycle_to_pending_review(client, headers, tokens):
    iid = report(client, headers("user1")).get_json()["incident_id"]
    p1 = pid(tokens, "responder1")
    r = client.post(f"/api/incidents/{iid}/assign", json={"personnel_ids": [p1]}, headers=headers("user1"))
    assert r.status_code == 200
    aid = r.get_json()["assignment_ids"][0]
    h = headers("responder1")
    for action, state in (("accept", "accepted"), ("en-route", "en_route"), ("on-scene", "on_scene")):
        assert client.post(f"/api/assignments/{aid}/{action}", headers=h).get_json()["state"] == state
    assert query("SELECT status FROM personnel WHERE id = ?", (p1,))[0]["status"] == "on-scene"
    client.post(f"/api/assignments/{aid}/complete", headers=h)
    a = query("SELECT * FROM assignments WHERE id = ?", (aid,))[0]
    assert all(a[k] for k in ("dispatched_at", "accepted_at", "en_route_at", "on_scene_at", "completed_at"))
    assert query("SELECT status FROM incidents WHERE id = ?", (iid,))[0]["status"] == "pending_review"
    assert query("SELECT status, assigned_incident_id FROM personnel WHERE id = ?", (p1,))[0] == {
        "status": "available", "assigned_incident_id": None}
    timings = client.get(f"/api/analytics/incidents/{iid}/timings", headers=headers("user1")).get_json()["units"]
    assert timings[0]["to_scene_min"] is not None


def test_invalid_transition_is_409(client, headers, tokens):
    iid = report(client, headers("user1")).get_json()["incident_id"]
    aid = client.post(f"/api/incidents/{iid}/assign", json={"personnel_ids": [pid(tokens, "responder1")]},
                      headers=headers("user1")).get_json()["assignment_ids"][0]
    assert client.post(f"/api/assignments/{aid}/complete", headers=headers("responder1")).status_code == 409
    assert client.post(f"/api/assignments/{aid}/accept", headers=headers("responder2")).status_code == 403


def test_assigning_busy_unit_returns_409_with_conflicts(client, headers, tokens):
    i1 = report(client, headers("user1")).get_json()["incident_id"]
    i2 = report(client, headers("user1"), type="medical", lat=19.3).get_json()["incident_id"]
    p1 = pid(tokens, "responder1")
    client.post(f"/api/incidents/{i1}/assign", json={"personnel_ids": [p1]}, headers=headers("user1"))
    r = client.post(f"/api/incidents/{i2}/assign", json={"personnel_ids": [p1]}, headers=headers("user1"))
    assert r.status_code == 409
    assert r.get_json()["conflicts"][0]["assigned_incident_id"] == i1


def test_worker_never_dispatches_suspected_fraud_or_pending(client, headers):
    place_all_units()
    fraud = report(client, headers("citizen"), severity="critical").get_json()["incident_id"]
    pending = report(client, headers("citizen2"), type="medical", severity="high", lat=19.2).get_json()["incident_id"]
    with db() as conn:
        conn.execute("UPDATE incidents SET trust_override = 'rejected', trust_state = 'suspected_fraud', dispatchable = 0 WHERE id = ?", (fraud,))
        conn.commit()
    assert worker().run_cycle() == 0
    assert query("SELECT COUNT(*) AS n FROM assignments")[0]["n"] == 0
    # confirming the pending one makes it dispatchable
    client.post(f"/api/incidents/{pending}/trust", json={"decision": "confirm"}, headers=headers("user1"))
    assert worker().run_cycle() == 1
    assert query("SELECT incident_id FROM assignments")[0]["incident_id"] == pending


def test_no_photo_critical_is_auto_dispatched_and_events_emitted(client, headers):
    place_all_units()
    iid = report(client, headers("citizen"), type="medical", severity="critical").get_json()["incident_id"]
    realtime.clear_sent()
    n = worker().run_cycle()
    assert n == 2  # medical/critical needs two medical units
    assigned = realtime.sent_events("personnel_assigned")
    assert {e[1]["incident_id"] for e in assigned} == {iid}
    assert realtime.sent_events("incident_updated")
    tl = query("SELECT metadata FROM incident_timeline WHERE incident_id = ? AND event_type = 'ai_dispatch'", (iid,))
    import json

    assert json.loads(tl[0]["metadata"])["decision_layer"] == "greedy-fallback"


def test_no_redispatch_after_completion(client, headers, tokens):
    place_all_units()
    iid = report(client, headers("user1"), type="medical", severity="high").get_json()["incident_id"]
    w = worker()
    assert w.run_cycle() == 1
    a = query("SELECT * FROM assignments")[0]
    who = [n for n in ("responder1", "responder2", "responder3") if pid(tokens, n) == a["personnel_id"]]
    h = headers(who[0]) if who else headers("user1")
    # old PWA flow: status 'available' == complete
    client.put(f"/api/personnel/{a['personnel_id']}/status", json={"status": "available"}, headers=h)
    assert query("SELECT status FROM incidents WHERE id = ?", (iid,))[0]["status"] == "pending_review"
    for _ in range(3):
        assert w.run_cycle() == 0
    assert query("SELECT COUNT(*) AS n FROM assignments")[0]["n"] == 1


def test_completed_slot_stays_filled_while_incident_active(client, headers, tokens):
    """Two units on a fire; one completes. The incident is still active but no replacement is sent."""
    place_all_units()
    iid = report(client, headers("user1"), type="medical", severity="critical").get_json()["incident_id"]
    w = worker()
    assert w.run_cycle() == 2
    first = query("SELECT * FROM assignments ORDER BY id")[0]
    with db() as conn:
        from services import assignments

        conn.execute("BEGIN IMMEDIATE")
        assignments.transition(conn, first["id"], "accepted")
        assignments.transition(conn, first["id"], "completed")
        conn.commit()
    assert query("SELECT status FROM incidents WHERE id = ?", (iid,))[0]["status"] == "active"
    assert w.run_cycle() == 0


def test_declined_pair_is_not_redispatched(client, headers, tokens):
    place_all_units()
    report(client, headers("user1"), type="fire", severity="medium")
    w = worker()
    assert w.run_cycle() == 1
    a = query("SELECT * FROM assignments")[0]
    with db() as conn:
        from services import assignments

        conn.execute("BEGIN IMMEDIATE")
        assignments.transition(conn, a["id"], "declined", reason="vehicle issue")
        conn.commit()
    w.run_cycle()
    rows = query("SELECT personnel_id, state FROM assignments ORDER BY id")
    assert all(r["personnel_id"] != a["personnel_id"] for r in rows[1:])


def test_greedy_allocator_prefers_matching_agency_and_nearest():
    inc = {"id": 1, "type": "fire", "severity": "medium", "lat": 19.0, "lng": 72.8, "assigned_agencies": []}
    people = [
        {"id": 1, "role": "Paramedic", "lat": 19.0, "lng": 72.8},
        {"id": 2, "role": "Firefighter", "lat": 19.2, "lng": 72.8},
        {"id": 3, "role": "Firefighter", "lat": 19.05, "lng": 72.8},
    ]
    m = GreedyFallbackAllocator().allocate([inc], people)
    assert [x["personnel"]["id"] for x in m] == [3]
    assert GreedyFallbackAllocator().allocate([inc], people, {(1, 3)})[0]["personnel"]["id"] == 2


def test_resolve_releases_units_and_cancels_assignments(client, headers, tokens):
    iid = report(client, headers("user1")).get_json()["incident_id"]
    p1 = pid(tokens, "responder1")
    client.post(f"/api/incidents/{iid}/assign", json={"personnel_ids": [p1]}, headers=headers("user1"))
    r = client.post(f"/api/incidents/{iid}/resolve", json={"confirm": True}, headers=headers("user1"))
    assert r.get_json()["status"] == "resolved"
    assert query("SELECT state FROM assignments")[0]["state"] == "cancelled"
    assert query("SELECT status FROM personnel WHERE id = ?", (p1,))[0]["status"] == "available"
