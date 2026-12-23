"""SMS, SOS mesh, IoT and voice channels all go through ingest_report."""
import json
import time

import pytest
from twilio.request_validator import RequestValidator

from auth.devices import register_device, sign
from database import db
from routes.sos_mesh import payload_hash
from tests.conftest import query

GEO = {"lat": 19.1197, "lng": 72.8468, "display_name": "Andheri, Mumbai"}


# ------------------------------------------------------------------ SMS
def sms(client, body, sid, sender="+919800000001", signed=True):
    url = "http://localhost/api/sms/webhook"
    form = {"Body": body, "From": sender, "MessageSid": sid}
    headers = {}
    if signed:
        headers["X-Twilio-Signature"] = RequestValidator("twilio-test-token").compute_signature(url, form)
    return client.post("/api/sms/webhook", data=form, headers=headers)


@pytest.fixture
def geocode_ok(monkeypatch):
    calls = []

    def fake(place):
        calls.append(place)
        return None if "nowhere" in (place or "").lower() else GEO

    monkeypatch.setattr("routes.sms.geocode", fake)
    return calls


def test_sms_requires_twilio_signature(client, geocode_ok):
    assert sms(client, "Fire at Andheri", "SM1", signed=False).status_code == 403
    r = sms(client, "Fire at Andheri", "SM1")
    assert r.status_code == 200 and b"Incident #" in r.data
    inc = query("SELECT * FROM incidents")[0]
    assert (inc["type"], inc["report_source"], inc["location_confidence"]) == ("fire", "sms", "geocoded")


def test_sms_retry_is_idempotent(client, geocode_ok):
    sms(client, "Fire at Andheri", "SM2")
    r = sms(client, "Fire at Andheri", "SM2")
    assert b"already received" in r.data
    assert len(query("SELECT * FROM incidents")) == 1


def test_sms_unknown_location_asks_for_landmark_then_completes(client, geocode_ok):
    r = sms(client, "Accident at nowhere road, people hurt", "SM3")
    assert b"need your location" in r.data
    assert query("SELECT * FROM incidents") == []
    assert query("SELECT status FROM report_events")[0]["status"] == "needs_location"
    r = sms(client, "Andheri station east", "SM4")
    assert b"Incident #" in r.data
    inc = query("SELECT * FROM incidents")[0]
    assert inc["type"] == "accident" and inc["lat"] == GEO["lat"]
    assert query("SELECT status FROM report_events ORDER BY id")[0]["status"] == "located"


def test_sms_never_defaults_to_delhi(client, geocode_ok):
    sms(client, "help there is a fire", "SM5")
    assert query("SELECT * FROM incidents") == []


def test_sms_hindi_marathi_keywords(client, geocode_ok):
    from routes.sms import parse_sms_content

    assert parse_sms_content("aag lagi hai near Dadar station")["type"] == "fire"
    assert parse_sms_content("baadh aa gayi at Kurla")["type"] == "flood"
    assert parse_sms_content("apghat jhala at Thane")["type"] == "accident"
    assert parse_sms_content("bachao bhukamp")["severity"] == "high"
    assert parse_sms_content("aag lagi hai near Dadar station")["location_name"] == "Dadar station"


def test_sms_status_lookup_only_for_reporter(client, geocode_ok):
    sms(client, "Fire at Andheri", "SM6")
    iid = query("SELECT id FROM incidents")[0]["id"]
    assert b"active" in sms(client, f"STATUS {iid}", "SM7").data
    assert b"No report" in sms(client, f"status {iid}", "SM8", sender="+910000000000").data


def test_sms_phone_masked_for_responders(client, geocode_ok, headers):
    sms(client, "Fire at Andheri", "SM9")
    inc = client.get("/api/incidents", headers=headers("responder1")).get_json()["incidents"][0]
    assert "reporter_phone" not in inc
    staff = client.get("/api/incidents", headers=headers("user1")).get_json()["incidents"][0]
    assert staff["reporter_phone"] == "+919800000001"


# ------------------------------------------------------------------ mesh
@pytest.fixture
def gateway():
    with db() as conn:
        secret = register_device(conn, "gw-1", "mesh_gateway", "Test gateway")
        conn.commit()
    return secret


def mesh_post(client, secret, path, body, device="gw-1", ts=None):
    raw = json.dumps(body).encode()
    ts = ts or int(time.time())
    return client.post(path, data=raw, content_type="application/json", headers={
        "X-Device-Id": device, "X-Timestamp": str(ts), "X-Signature": sign(secret, ts, raw)})


def bundle(msg_id, **kw):
    b = {"msg_id": msg_id, "priority": "P0", "origin_ts": "2026-12-03T10:00:00Z", "lat": 19.07, "lng": 72.87,
         "type": "medical", "hop_count": 3, "ttl": 5}
    b.update(kw)
    return b


def test_mesh_requires_valid_signature(client, gateway):
    body = {"gateway_id": "gw-1", "bundles": [bundle("m-1")]}
    assert client.post("/api/mesh/sync", json=body).status_code == 401
    assert mesh_post(client, "wrong-secret", "/api/mesh/sync", body).status_code == 401
    assert mesh_post(client, gateway, "/api/mesh/sync", body, ts=int(time.time()) - 3600).status_code == 401
    assert mesh_post(client, gateway, "/api/mesh/sync", body, device="unknown").status_code == 401


def test_mesh_batch_acks(client, gateway):
    good = bundle("m-1")
    good["payload_hash"] = payload_hash(good)
    bad_hash = bundle("m-2", lat=19.5, payload_hash="00" * 32)
    body = {"bundles": [good, bundle("m-3", lat="19.0705", lng="72.8702"), bundle("m-4", priority="P2"),
                        bad_hash, {"msg_id": "m-5", "lat": 999}]}
    r = mesh_post(client, gateway, "/api/mesh/sync", body)
    acks = {a["msg_id"]: a["status"] for a in r.get_json()["acks"]}
    assert acks == {"m-1": "stored", "m-3": "merged", "m-4": "stored", "m-2": "rejected", "m-5": "rejected"}
    incidents = query("SELECT * FROM incidents")
    assert len(incidents) == 1 and incidents[0]["report_count"] == 2
    assert incidents[0]["severity"] == "critical"  # P0 -> critical
    r2 = mesh_post(client, gateway, "/api/mesh/sync", body)
    assert {a["status"] for a in r2.get_json()["acks"] if a["msg_id"] in ("m-1", "m-3", "m-4")} == {"duplicate"}
    assert len(query("SELECT * FROM mesh_bundles")) == 3


def test_mesh_escalates_severity_on_merge(client, gateway):
    mesh_post(client, gateway, "/api/mesh/sync", {"bundles": [bundle("e-1", priority="P1", severity="medium")]})
    mesh_post(client, gateway, "/api/mesh/sync", {"bundles": [bundle("e-2", severity="medium")]})
    mesh_post(client, gateway, "/api/mesh/sync", {"bundles": [bundle("e-3", severity="critical")]})
    assert query("SELECT severity FROM incidents")[0]["severity"] == "critical"


def test_legacy_sosmesh_shim(client, gateway):
    body = {"msg_id": "legacy-1", "name": "A", "latitude": "19.07", "longitude": 72.87, "emergency": "Fire",
            "timestamp": 1770233307256}
    r = mesh_post(client, gateway, "/api/sosmesh", body)
    assert r.status_code == 201 and r.get_json()["status"] == "created"
    assert mesh_post(client, gateway, "/api/sosmesh", body).get_json()["status"] == "already_exists"


def test_dispatcher_registers_gateway(client, headers):
    r = client.post("/api/mesh/devices", json={"device_id": "gw-9"}, headers=headers("user1"))
    assert r.status_code == 201 and len(r.get_json()["secret"]) > 20


# ------------------------------------------------------------------ IoT
def test_iot_unknown_node_rejected_and_not_auto_registered(client):
    r = client.post("/api/iot/stream", json={"system_id": "ghost", "temperature": 99},
                    headers={"X-Device-Key": "gateway-test-key"})
    assert r.status_code == 403
    from iot_database import get_iot_db_connection

    conn = get_iot_db_connection()
    assert conn.execute("SELECT COUNT(*) FROM iot_configs").fetchone()[0] == 0
    conn.close()


def test_iot_registered_node_creates_trusted_incident_with_throttle(client, headers):
    r = client.post("/api/iot/configs", json={"system_id": "node1", "lat": 19.1, "lng": 72.9, "location_name": "Dadar"},
                    headers=headers("admin"))
    key = r.get_json()["device_key"]
    reading = {"system_id": "node1", "temperature": 80, "gas_voltage": 1.0}
    assert client.post("/api/iot/stream", json=reading).status_code == 401
    assert client.post("/api/iot/stream", json=reading, headers={"X-Device-Key": "nope"}).status_code == 401
    r = client.post("/api/iot/stream", json=reading, headers={"X-Device-Key": key})
    assert r.get_json()["alerts_triggered"] == 1
    client.post("/api/iot/stream", json=reading, headers={"X-Device-Key": "gateway-test-key"})
    incidents = query("SELECT * FROM incidents")
    assert len(incidents) == 1
    assert incidents[0]["trust_state"] == "trusted" and incidents[0]["report_count"] == 1  # second reading throttled


# ------------------------------------------------------------------ voice
def test_voice_finalize_creates_incident(client, headers, monkeypatch):
    monkeypatch.setattr("utils.ai_utils.ai_handler.extract_report",
                        lambda t: {"type": "fire", "severity": "critical", "location": "Bandra", "victims": 2,
                                   "summary": "Kitchen fire"})
    hist = [{"role": "user", "content": "there is a fire"}, {"role": "model", "content": "Where?"}]
    assert client.post("/api/voice-bot/finalize", json={"history": hist}, headers=headers("citizen")).status_code == 400
    r = client.post("/api/voice-bot/finalize", json={"history": hist, "lat": 19.06, "lng": 72.83, "client_id": "v1"},
                    headers=headers("citizen"))
    assert r.status_code == 201
    inc = query("SELECT * FROM incidents")[0]
    assert (inc["report_source"], inc["severity"], inc["victims_count"]) == ("voice", "critical", 2)


def test_voice_chat_without_key_is_503_not_crash(client, headers):
    assert client.post("/api/voice-bot/chat", json={"text": "hi"}, headers=headers("citizen")).status_code == 503
