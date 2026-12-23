"""Every route is either explicitly public or guarded, and guards are enforced."""
import re

import pytest

import app as app_module
from tests.conftest import report

RULES = [r for r in app_module.app.url_map.iter_rules() if r.endpoint != "static"]


def _view(rule):
    return app_module.app.view_functions[rule.endpoint]


def _url(rule):
    return re.sub(r"<(?:[a-z]+:)?([a-z_]+)>", lambda m: "1" if "id" in m.group(1) else "x", rule.rule)


def test_every_route_is_public_or_guarded():
    unguarded = [r.rule for r in RULES if not hasattr(_view(r), "_auth_roles") and not hasattr(_view(r), "_public_reason")]
    assert unguarded == []


PUBLIC = {r.rule for r in RULES if hasattr(_view(r), "_public_reason")}


def test_public_routes_are_the_expected_set():
    assert PUBLIC == {
        "/", "/health", "/uploads/<path:filename>", "/internal/emit",
        "/api/auth/login", "/api/auth/refresh", "/api/auth/register",
        "/api/sms/webhook", "/api/iot/stream", "/api/sosmesh", "/api/mesh/sync",
    }


@pytest.mark.parametrize("rule", [r for r in RULES if not hasattr(_view(r), "_public_reason")], ids=lambda r: f"{sorted(r.methods - {'HEAD', 'OPTIONS'})}{r.rule}")
def test_guarded_route_returns_401_without_token(client, rule):
    for method in rule.methods - {"HEAD", "OPTIONS"}:
        resp = client.open(_url(rule), method=method, json={})
        assert resp.status_code == 401, f"{method} {rule.rule} -> {resp.status_code}"


DISPATCHER_ONLY = [
    ("GET", "/api/attachments"),
    ("PUT", "/api/incidents/1"),
    ("POST", "/api/incidents/1/assign"),
    ("POST", "/api/incidents/1/trust"),
    ("GET", "/api/incidents/review-queue"),
    ("POST", "/api/alerts"),
    ("POST", "/api/alerts/geofence"),
    ("DELETE", "/api/alerts/geofence/1"),
    ("POST", "/api/resources"),
    ("PUT", "/api/resources/1"),
    ("GET", "/api/analytics/dashboard"),
    ("POST", "/api/notifications/broadcast"),
    ("GET", "/api/sosmesh/messages"),
    ("POST", "/api/mesh/devices"),
    ("GET", "/api/iot/configs"),
    ("GET", "/api/ai/health"),
    ("GET", "/api/ai/audit"),
]
ADMIN_ONLY = [
    ("GET", "/api/auth/users"),
    ("POST", "/api/auth/register-responder"),
    ("POST", "/api/iot/configs"),
    ("POST", "/api/personnel"),
]


@pytest.mark.parametrize("method,url", DISPATCHER_ONLY + ADMIN_ONLY)
def test_citizen_and_responder_are_forbidden_on_staff_routes(client, headers, method, url):
    for who in ("citizen", "responder1"):
        assert client.open(url, method=method, json={}, headers=headers(who)).status_code == 403


@pytest.mark.parametrize("method,url", ADMIN_ONLY)
def test_dispatcher_is_forbidden_on_admin_routes(client, headers, method, url):
    assert client.open(url, method=method, json={}, headers=headers("user1")).status_code == 403


def test_citizen_cannot_see_personnel_or_comms(client, headers):
    assert client.get("/api/personnel", headers=headers("citizen")).status_code == 403
    assert client.get("/api/comms/incident/1", headers=headers("citizen")).status_code == 403


def test_responder_cannot_act_for_another_unit(client, headers, tokens):
    other = tokens["responder2"]["user"]["personnel_id"]
    h = headers("responder1")
    assert client.put(f"/api/personnel/{other}/status", json={"status": "off-duty"}, headers=h).status_code == 403
    assert client.put(f"/api/personnel/{other}/location", json={"lat": 1, "lng": 1}, headers=h).status_code == 403
    assert client.post(f"/api/personnel/{other}/assign", json={"incident_id": 1}, headers=h).status_code == 403


def test_citizen_sees_only_trusted_incidents_and_own_without_pii(client, headers):
    report(client, headers("citizen2"), type="medical", severity="high", lat=19.2, lng=72.95)
    mine = report(client, headers("citizen"), severity="high").get_json()["incident_id"]
    report(client, headers("user1"), type="accident", lat=19.1, lng=72.9, reporter_phone="+919876543210")
    listed = client.get("/api/incidents", headers=headers("citizen")).get_json()["incidents"]
    ids = {i["id"] for i in listed}
    assert mine in ids
    assert len(ids) == 2  # own + the dispatcher-created (trusted) one; not the other citizen's pending report
    for inc in listed:
        assert "reporter_phone" not in inc or inc["reporter_phone"] is None or "*" in inc["reporter_phone"]
    other = [i for i in listed if i["id"] != mine][0]
    assert "reported_by" not in other


def test_citizen_cannot_upload_to_someone_elses_incident(client, headers):
    from tests.conftest import jpeg_bytes

    iid = report(client, headers("citizen2")).get_json()["incident_id"]
    r = client.post(f"/api/incidents/{iid}/upload", data={"file": (jpeg_bytes(), "a.jpg")}, headers=headers("citizen"),
                    content_type="multipart/form-data")
    assert r.status_code == 403


def test_responder_cannot_confirm_resolution(client, headers):
    iid = report(client, headers("user1")).get_json()["incident_id"]
    r = client.post(f"/api/incidents/{iid}/resolve", json={"confirm": True}, headers=headers("responder1"))
    assert r.get_json()["status"] == "pending_review"
    r = client.post(f"/api/incidents/{iid}/resolve", json={"action": "cancel"}, headers=headers("responder1"))
    assert r.status_code == 403
