import pytest

from services.trust import compute_trust
from tests.conftest import query, report

POLICY = {"no_photo_p0_dispatch": True, "trusted_sources": ("iot_sensor", "dispatcher")}


def v(verdict, primary=True):
    return {"verdict": verdict, "is_primary": int(primary)}


def r(key, status="created", source="web"):
    return {"reporter_key": key, "status": status, "source": source}


@pytest.mark.parametrize(
    "incident,verifs,reports,expected",
    [
        ({"trust_override": "confirmed"}, [v("fraud")], [], ("dispatcher_confirmed", True)),
        ({"trust_override": "rejected"}, [v("match")], [], ("suspected_fraud", False)),
        ({"report_source": "iot_sensor"}, [], [r("iot:1")], ("trusted", True)),
        ({"report_source": "web"}, [], [r("user:1"), r("user:2", "merged")], ("trusted", True)),
        ({"report_source": "web"}, [], [r("user:1"), r("user:1", "merged")], ("pending", False)),
        ({"report_source": "web", "has_photo": True}, [v("match")], [r("user:1")], ("trusted", True)),
        ({"report_source": "web", "has_photo": True}, [v("fraud")], [r("user:1")], ("suspected_fraud", False)),
        ({"report_source": "web", "has_photo": True}, [v("mismatch")], [r("user:1")], ("suspected_fraud", False)),
        ({"report_source": "web", "has_photo": True}, [v("abstain")], [r("user:1")], ("unverified", False)),
        ({"report_source": "web", "has_photo": True}, [v("match", primary=False)], [r("user:1")], ("pending", False)),
        ({"report_source": "web", "severity": "critical"}, [], [r("user:1")], ("pending", True)),
        ({"report_source": "web", "severity": "critical", "has_photo": True}, [], [r("user:1")], ("pending", False)),
        ({"report_source": "web", "severity": "high"}, [], [r("user:1")], ("pending", False)),
        ({"report_source": "web", "severity": "critical", "has_photo": True}, [v("fraud")], [], ("suspected_fraud", False)),
    ],
)
def test_compute_trust(incident, verifs, reports, expected):
    assert compute_trust(incident, verifs, reports, POLICY) == expected


def test_policy_flag_disables_no_photo_p0():
    assert compute_trust({"severity": "critical"}, [], [], {**POLICY, "no_photo_p0_dispatch": False}) == ("pending", False)


def test_corroboration_by_second_reporter_makes_incident_dispatchable(client, headers):
    a = report(client, headers("citizen"), severity="high").get_json()
    assert a["trust_state"] == "pending"
    b = report(client, headers("citizen2"), severity="high").get_json()
    assert b["status"] == "merged" and b["trust_state"] == "trusted"
    assert query("SELECT dispatchable FROM incidents WHERE id = ?", (a["incident_id"],))[0]["dispatchable"] == 1


def test_dispatcher_confirm_and_reject_are_logged(client, headers):
    iid = report(client, headers("citizen")).get_json()["incident_id"]
    queue = client.get("/api/incidents/review-queue", headers=headers("user1")).get_json()["incidents"]
    assert iid in [i["id"] for i in queue]
    r = client.post(f"/api/incidents/{iid}/trust", json={"decision": "confirm", "reason": "called back"}, headers=headers("user1"))
    assert r.get_json()["trust_state"] == "dispatcher_confirmed" and r.get_json()["dispatchable"]
    events = {t["event_type"] for t in query("SELECT event_type FROM incident_timeline WHERE incident_id = ?", (iid,))}
    assert {"dispatcher_confirm", "trust_changed"} <= events

    iid2 = report(client, headers("citizen2"), type="medical", lat=19.2).get_json()["incident_id"]
    client.post(f"/api/incidents/{iid2}/trust", json={"decision": "reject"}, headers=headers("user1"))
    row = query("SELECT status, trust_state FROM incidents WHERE id = ?", (iid2,))[0]
    assert row == {"status": "cancelled", "trust_state": "suspected_fraud"}


def test_dispatcher_created_incident_is_trusted(client, headers):
    body = report(client, headers("user1")).get_json()
    assert body["trust_state"] == "trusted"
