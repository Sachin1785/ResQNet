"""Happy-path smoke tests for the dashboard CRUD endpoints."""
from tests.conftest import report


def test_resources_crud(client, headers):
    h = headers("user1")
    rid = client.post("/api/resources", json={"name": "Ambulance 7", "type": "ambulance", "is_public": True}, headers=h).get_json()["id"]
    assert client.put(f"/api/resources/{rid}", json={"status": "maintenance"}, headers=h).status_code == 200
    assert client.put("/api/resources/999", json={"status": "x"}, headers=h).status_code == 404
    assert client.get("/api/resources?status=maintenance", headers=headers("responder1")).get_json()["count"] == 1
    assert client.get("/api/resources/public", headers=headers("citizen")).get_json()["count"] == 0


def test_alerts_and_geofences(client, headers):
    h = headers("user1")
    assert client.post("/api/alerts", json={"lat": 19.0, "lng": 72.8, "radius": 1000, "message": "Flooding", "severity": "high"}, headers=h).status_code == 201
    near = client.get("/api/alerts/nearby?lat=19.001&lng=72.8", headers=headers("citizen")).get_json()
    assert near["count"] == 1
    assert client.post("/api/alerts/geofence", json={"name": "Z", "lat": 19, "lng": 72.8, "radius": 5, "zone_type": "danger"}, headers=h).status_code == 400
    zid = client.post("/api/alerts/geofence", json={"name": "Z", "lat": 19, "lng": 72.8, "radius": 200, "zone_type": "danger"}, headers=h).get_json()["zone_id"]
    assert client.post("/api/alerts/geofence/check", json={"lat": 19.0001, "lng": 72.8}, headers=headers("citizen")).get_json()["breached"]
    assert client.put(f"/api/alerts/geofence/{zid}", json={"radius": 300}, headers=h).status_code == 200
    assert client.delete(f"/api/alerts/geofence/{zid}", headers=h).status_code == 200
    assert client.get("/api/alerts/geofence", headers=headers("citizen")).get_json()["count"] == 0


def test_notifications_and_broadcast(client, headers):
    report(client, headers("citizen"))
    assert client.get("/api/notifications", headers=headers("user1")).get_json()["count"] == 1
    assert client.get("/api/notifications", headers=headers("citizen")).get_json()["count"] == 0
    client.post("/api/notifications/broadcast", json={"title": "Evacuate", "message": "Zone A", "public": True}, headers=headers("user1"))
    notes = client.get("/api/notifications", headers=headers("citizen")).get_json()["notifications"]
    assert [n["title"] for n in notes] == ["Evacuate"]
    assert client.put(f"/api/notifications/{notes[0]['id']}/read", headers=headers("citizen")).status_code == 200


def test_analytics_endpoints(client, headers):
    report(client, headers("user1"))
    h = headers("user1")
    for url in ("/api/analytics/dashboard", "/api/analytics/incidents?days=7", "/api/analytics/personnel",
                "/api/analytics/resources", "/api/analytics/heatmap"):
        assert client.get(url, headers=h).status_code == 200, url
    assert client.get("/api/analytics/heatmap", headers=h).get_json()["count"] == 1
    assert client.get("/api/analytics/response-time/1", headers=h).status_code == 404


def test_personnel_views_and_self_assign(client, headers, tokens):
    iid = report(client, headers("user1")).get_json()["incident_id"]
    me = tokens["responder1"]["user"]
    h = headers("responder1")
    assert client.get("/api/personnel/available", headers=h).get_json()["count"] == 5
    assert client.get(f"/api/personnel/user/{me['id']}", headers=h).status_code == 200
    assert client.get(f"/api/personnel/user/{tokens['responder2']['user']['id']}", headers=h).status_code == 403
    r = client.post(f"/api/personnel/{me['personnel_id']}/assign", json={"incident_id": iid}, headers=h)
    assert r.status_code == 200
    detail = client.get(f"/api/personnel/{me['personnel_id']}", headers=h).get_json()["personnel"]
    assert detail["assignment"]["state"] == "accepted" and detail["assigned_incident"]["id"] == iid
    assert client.get(f"/api/assignments?incident_id={iid}&active=1", headers=headers("user1")).get_json()["count"] == 1
    assert client.put(f"/api/personnel/{me['personnel_id']}/location", json={"lat": 19.0, "lng": 72.8}, headers=h).status_code == 200
    assert client.post("/api/personnel", json={"name": "New", "role": "Paramedic"}, headers=headers("admin")).status_code == 201


def test_incident_detail_update_and_comms(client, headers, tokens):
    iid = report(client, headers("user1")).get_json()["incident_id"]
    h = headers("user1")
    assert client.put(f"/api/incidents/{iid}", json={"severity": "critical", "victims_count": 3}, headers=h).status_code == 200
    assert client.put(f"/api/incidents/{iid}", json={"severity": "cosmic"}, headers=h).status_code == 400
    d = client.get(f"/api/incidents/{iid}", headers=h).get_json()["incident"]
    assert d["severity"] == "critical" and d["timeline"] and "verifications" in d
    assert client.post(f"/api/incidents/{iid}/timeline", json={"event_type": "note", "description": "Road blocked"}, headers=h).status_code == 201
    assert client.post("/api/comms", json={"incident_id": iid, "message": "Units en route"}, headers=h).status_code == 201
    assert client.get(f"/api/comms/incident/{iid}", headers=h).get_json()["count"] == 1
    assert client.get("/api/comms/unread", headers=h).get_json()["count"] == 1
    assert client.get("/api/comms/broadcast", headers=headers("responder1")).status_code == 200
    assert client.put(f"/api/incidents/{iid}", json={"status": "cancelled"}, headers=h).get_json()["status"] == "cancelled"
    assert client.get(f"/api/incidents/{iid}", headers=headers("citizen")).status_code == 404
