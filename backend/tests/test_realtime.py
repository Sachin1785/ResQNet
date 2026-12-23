"""Socket.IO auth, real-time delivery, incident chat rooms, GPS throttling, geofences."""
import pytest

import sockets
from config import Config
from tests.conftest import query, report


def sio_client(app, socketio, token):
    return socketio.test_client(app, auth={"token": token} if token else None)


def events(c, name):
    return [e["args"][0] for e in c.get_received() if e["name"] == name]


def test_connect_requires_valid_token(app, socketio, tokens):
    assert not sio_client(app, socketio, None).is_connected()
    assert not sio_client(app, socketio, "garbage").is_connected()
    c = sio_client(app, socketio, tokens["user1"]["access_token"])
    assert c.is_connected()
    assert events(c, "connection_established")[0]["role"] == "dispatcher"


def test_new_incident_reaches_dashboard_and_responders_without_refresh(app, socketio, client, headers, tokens):
    dash = sio_client(app, socketio, tokens["user1"]["access_token"])
    resp = sio_client(app, socketio, tokens["responder1"]["access_token"])
    cit = sio_client(app, socketio, tokens["citizen2"]["access_token"])
    for c in (dash, resp, cit):
        c.get_received()
    iid = report(client, headers("citizen")).get_json()["incident_id"]
    assert events(dash, "incident_created")[0]["id"] == iid
    assert events(resp, "incident_created")[0]["id"] == iid
    citizen_payload = events(cit, "incident_created")[0]
    assert citizen_payload == {"incident_id": iid}  # refresh hint only, no details


def test_incident_chat_room_authorisation(app, socketio, client, headers, tokens):
    iid = report(client, headers("user1")).get_json()["incident_id"]
    p1 = tokens["responder1"]["user"]["personnel_id"]
    client.post(f"/api/incidents/{iid}/assign", json={"personnel_ids": [p1]}, headers=headers("user1"))
    assigned = sio_client(app, socketio, tokens["responder1"]["access_token"])
    other = sio_client(app, socketio, tokens["responder2"]["access_token"])
    dash = sio_client(app, socketio, tokens["user1"]["access_token"])
    assert assigned.emit("join_incident", {"incident_id": iid}, callback=True)["ok"]
    assert not other.emit("join_incident", {"incident_id": iid}, callback=True)["ok"]
    assert dash.emit("join_incident", {"incident_id": iid}, callback=True)["ok"]
    for c in (assigned, other, dash):
        c.get_received()
    assert dash.emit("new_message", {"incident_id": iid, "message": "Status?"}, callback=True)["ok"]
    assert not other.emit("new_message", {"incident_id": iid, "message": "spoof"}, callback=True)["ok"]
    got = events(assigned, "message_received")
    assert got and got[0]["sender_name"] == "Command Center Dispatcher"
    assert events(other, "message_received") == []
    assert client.get(f"/api/comms/incident/{iid}", headers=headers("responder2")).status_code == 403
    assert client.get(f"/api/comms/incident/{iid}", headers=headers("responder1")).status_code == 200


def test_location_update_auth_and_db_write_throttle(app, socketio, tokens, monkeypatch):
    me = tokens["responder1"]["user"]["personnel_id"]
    other = tokens["responder2"]["user"]["personnel_id"]
    c = sio_client(app, socketio, tokens["responder1"]["access_token"])
    dash = sio_client(app, socketio, tokens["user1"]["access_token"])
    assert not c.emit("location_update", {"personnel_id": other, "lat": 19.0, "lng": 72.8}, callback=True)["ok"]
    writes = []
    import database

    real = database.write_txn

    def counting():
        writes.append(1)
        return real()

    monkeypatch.setattr(sockets, "write_txn", counting)
    clock = [1000.0]
    monkeypatch.setattr(sockets.time, "time", lambda: clock[0])
    dash.get_received()
    for i in range(6):  # one update every 10 s for 60 s
        assert c.emit("location_update", {"lat": 19.0 + i * 0.001, "lng": 72.8}, callback=True)["ok"]
        clock[0] += 10
    assert len(events(dash, "personnel_location_updated")) == 6  # every update broadcast
    assert len(writes) == 2  # ... but at most one DB write per 30 s
    assert sockets.live_location(me)[0] == pytest.approx(19.005)


def test_server_side_geofence_alert_once_per_entry(app, socketio, client, headers, tokens):
    client.post("/api/alerts/geofence", json={"name": "Chemical leak", "lat": 19.0, "lng": 72.8, "radius": 300,
                                              "zone_type": "danger"}, headers=headers("user1"))
    c = sio_client(app, socketio, tokens["responder1"]["access_token"])
    dash = sio_client(app, socketio, tokens["user1"]["access_token"])
    for c_ in (c, dash):
        c_.get_received()
    for lat in (19.01, 19.0001, 19.0002, 19.01, 19.0001):  # outside, in, in, out, in
        c.emit("location_update", {"lat": lat, "lng": 72.8}, callback=True)
    assert len(events(c, "geofence_alert")) == 2
    assert len(events(dash, "geofence_alert")) == 2


def test_proximity_alert_for_nearby_critical_incident(app, socketio, client, headers, tokens):
    report(client, headers("user1"), severity="critical", lat=19.0, lng=72.8)
    c = sio_client(app, socketio, tokens["responder1"]["access_token"])
    c.get_received()
    c.emit("location_update", {"lat": 19.005, "lng": 72.8}, callback=True)
    c.emit("location_update", {"lat": 19.006, "lng": 72.8}, callback=True)
    assert len(events(c, "proximity_alert")) == 1


def test_status_update_socket_maps_to_lifecycle(app, socketio, client, headers, tokens):
    iid = report(client, headers("user1")).get_json()["incident_id"]
    p1 = tokens["responder1"]["user"]["personnel_id"]
    client.post(f"/api/incidents/{iid}/assign", json={"personnel_ids": [p1]}, headers=headers("user1"))
    c = sio_client(app, socketio, tokens["responder1"]["access_token"])
    assert c.emit("status_update", {"status": "on-scene"}, callback=True)["ok"]
    assert query("SELECT state FROM assignments")[0]["state"] == "on_scene"


def test_citizen_cannot_broadcast_or_relay_incident_updates(app, socketio, tokens):
    c = sio_client(app, socketio, tokens["citizen"]["access_token"])
    assert not c.emit("broadcast_message", {"message": "fake evacuation"}, callback=True)["ok"]
    assert not c.emit("incident_update", {"incident_id": 1}, callback=True)["ok"]


def test_internal_emit_requires_secret(client, app, socketio, tokens):
    dash = sio_client(app, socketio, tokens["user1"]["access_token"])
    dash.get_received()
    body = {"event": "personnel_assigned", "data": {"incident_id": 5}, "to": ["dispatch"]}
    assert client.post("/internal/emit", json=body).status_code == 403
    assert client.post("/internal/emit", json=body, headers={"X-Internal-Secret": "wrong"}).status_code == 403
    assert client.post("/internal/emit", json=body, headers={"X-Internal-Secret": Config.INTERNAL_EMIT_SECRET}).status_code == 200
    assert events(dash, "personnel_assigned") == [{"incident_id": 5}]


def test_worker_process_emits_over_http_bridge(monkeypatch):
    """With no in-process socketio and no Redis, realtime posts to /internal/emit."""
    from services import realtime

    sent = []

    class Resp:
        ok = True

    monkeypatch.setattr(realtime, "_socketio", None)
    monkeypatch.setattr(realtime.requests, "post", lambda url, json, headers, timeout: sent.append((url, json, headers)) or Resp())
    assert realtime.emit("incident_updated", {"incident_id": 1})
    assert sent[0][1]["event"] == "incident_updated"
    assert sent[0][2]["X-Internal-Secret"] == Config.INTERNAL_EMIT_SECRET


def test_health_queries_database(client, monkeypatch):
    body = client.get("/health").get_json()
    assert body == {"status": "healthy", "database": "connected", "schema_version": 2}
    monkeypatch.setattr(Config, "DATABASE_PATH", "/nonexistent/dir/x.db")
    assert client.get("/health").status_code == 503


def test_proximity_alerts_are_capped_and_nearest_first(app, socketio, client, headers, tokens):
    for i in range(6):
        report(client, headers("user1"), type=["fire", "medical", "accident", "flood", "collapse", "rescue"][i],
               severity="critical", lat=19.0 + i * 0.002, lng=72.8)
    c = sio_client(app, socketio, tokens["responder1"]["access_token"])
    c.get_received()
    c.emit("location_update", {"lat": 19.0, "lng": 72.8}, callback=True)
    first = events(c, "proximity_alert")
    assert len(first) == 3
    assert [round(a["location"]["lat"], 3) for a in first] == [19.0, 19.002, 19.004]
    c.emit("location_update", {"lat": 19.0, "lng": 72.8}, callback=True)
    assert len(events(c, "proximity_alert")) == 3  # the next three, not repeats
