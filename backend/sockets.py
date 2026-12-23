"""Socket.IO handlers. Every connection must present a valid access token.

    io(url, { auth: { token } })

On connect the client joins its role room (dispatch | responders | citizens) and user_<id>.
Events that act on a unit are only accepted for the caller's own personnel record (or from
dispatch). Incident chat rooms require dispatch or an active assignment on that incident.
Client-reported geofence breaches are no longer accepted: the server evaluates geofences on
every location update.
"""
import logging
import threading
import time

from flask import request
from flask_socketio import ConnectionRefusedError, emit, join_room, leave_room

from auth.security import TokenError, decode_token
from config import Config
from database import db, write_txn
from domain.states import PERSONNEL_STATUSES
from services import assignments, geofence, realtime
from utils.timeutil import utcnow_iso

log = logging.getLogger(__name__)
_sessions = {}  # sid -> claims
_last_location = {}  # personnel_id -> (lat, lng, ts)
_last_persist = {}  # personnel_id -> ts
_lock = threading.Lock()


def _claims():
    return _sessions.get(request.sid)


def _may_act_for(claims, personnel_id):
    if not claims:
        return False
    if claims["role"] in ("dispatcher", "admin"):
        return True
    return claims["role"] == "responder" and claims.get("pid") is not None and int(claims["pid"]) == int(personnel_id)


def handle_location(personnel_id, lat, lng, now=None):
    """Broadcast immediately; persist at most every GPS_PERSIST_INTERVAL_SECONDS per unit."""
    now = now or time.time()
    with db() as conn:
        person = conn.execute(
            "SELECT id, user_id, name, status, assigned_incident_id FROM personnel WHERE id = ?", (personnel_id,)
        ).fetchone()
        if not person:
            return False
        person = dict(person)
        entered, nearby = geofence.evaluate(conn, personnel_id, lat, lng)
    with _lock:
        _last_location[personnel_id] = (lat, lng, now)
        persist = now - _last_persist.get(personnel_id, 0) >= Config.GPS_PERSIST_INTERVAL_SECONDS
        if persist:
            _last_persist[personnel_id] = now
    if persist:
        with write_txn() as conn:
            conn.execute("UPDATE personnel SET lat = ?, lng = ?, updated_at = ? WHERE id = ?",
                         (lat, lng, utcnow_iso(), personnel_id))
    payload = {"personnel_id": personnel_id, "name": person["name"], "location": {"lat": lat, "lng": lng},
               "status": person["status"]}
    # Dispatch sees every unit; responders only see teammates on the same incident.
    # (Broadcasting every position to every responder was O(units^2) and capped the swarm.)
    targets = [realtime.ROOM_DISPATCH]
    if person["assigned_incident_id"]:
        targets.append(realtime.incident_room(person["assigned_incident_id"]))
    realtime.emit("personnel_location_updated", payload, room=targets)
    for zone in entered:
        alert = {"zone_id": zone["id"], "zone_name": zone["name"], "zone_type": zone["zone_type"],
                 "personnel_id": personnel_id, "name": person["name"], "location": {"lat": lat, "lng": lng},
                 "alert_type": "breach", "priority": "critical"}
        realtime.emit("geofence_alert", alert, room=[realtime.ROOM_DISPATCH, realtime.user_room(person["user_id"])])
    for inc in nearby:
        realtime.emit("proximity_alert", {"incident_id": inc["id"], "title": inc["title"], "severity": inc["severity"],
                                          "type": inc["type"], "location": {"lat": inc["lat"], "lng": inc["lng"]}},
                      room=realtime.user_room(person["user_id"]))
    return True


def live_location(personnel_id):
    return _last_location.get(personnel_id)


def persisted_count_reset():
    with _lock:
        _last_location.clear()
        _last_persist.clear()


def register(socketio):
    @socketio.on("connect")
    def on_connect(auth=None):
        token = (auth or {}).get("token") if isinstance(auth, dict) else None
        token = token or request.args.get("token")
        try:
            claims = decode_token(token)
        except TokenError:
            raise ConnectionRefusedError("unauthorized") from None
        _sessions[request.sid] = claims
        join_room(realtime.role_room(claims["role"]))
        join_room(realtime.user_room(claims["user_id"]))
        emit("connection_established", {"message": "Connected to ResQNet", "sid": request.sid,
                                        "role": claims["role"]})

    @socketio.on("disconnect")
    def on_disconnect(*_args):
        _sessions.pop(request.sid, None)

    @socketio.on("join_incident")
    def on_join_incident(data):
        from routes.communications import can_access_incident_chat

        claims = _claims()
        incident_id = (data or {}).get("incident_id")
        if not claims or not incident_id:
            return {"ok": False, "error": "unauthorized"}
        with db() as conn:
            allowed = can_access_incident_chat(conn, claims, int(incident_id))
        if not allowed:
            emit("error", {"event": "join_incident", "error": "forbidden"})
            return {"ok": False, "error": "forbidden"}
        join_room(realtime.incident_room(incident_id))
        emit("joined_incident", {"incident_id": incident_id})
        return {"ok": True}

    @socketio.on("leave_incident")
    def on_leave_incident(data):
        incident_id = (data or {}).get("incident_id")
        if incident_id:
            leave_room(realtime.incident_room(incident_id))
            emit("left_incident", {"incident_id": incident_id})

    @socketio.on("location_update")
    def on_location_update(data):
        claims = _claims()
        data = data or {}
        pid = data.get("personnel_id") or (claims or {}).get("pid")
        try:
            lat, lng = float(data.get("lat")), float(data.get("lng"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "lat/lng must be numbers"}
        if pid is None or not _may_act_for(claims, pid):
            return {"ok": False, "error": "forbidden"}
        return {"ok": handle_location(int(pid), lat, lng)}

    @socketio.on("status_update")
    def on_status_update(data):
        claims = _claims()
        data = data or {}
        pid, status = data.get("personnel_id") or (claims or {}).get("pid"), data.get("status")
        if pid is None or not _may_act_for(claims, pid):
            return {"ok": False, "error": "forbidden"}
        if status not in PERSONNEL_STATUSES:
            return {"ok": False, "error": "invalid status"}
        try:
            with write_txn() as conn:
                events = assignments.apply_personnel_status(conn, int(pid), status, actor=claims)
        except assignments.AssignmentError as exc:
            return {"ok": False, "error": str(exc)}
        for name, payload in events:
            realtime.emit(name, payload, audience="ops")
        return {"ok": True}

    @socketio.on("new_message")
    def on_new_message(data):
        from routes.communications import can_access_incident_chat

        claims = _claims()
        data = data or {}
        incident_id, message = data.get("incident_id"), (data.get("message") or "").strip()[:2000]
        if not claims or not incident_id or not message:
            return {"ok": False, "error": "invalid"}
        now = utcnow_iso()
        with db() as conn:
            if not can_access_incident_chat(conn, claims, int(incident_id)):
                return {"ok": False, "error": "forbidden"}
            cur = conn.execute(
                "INSERT INTO communications (incident_id, sender_id, sender_name, message, type, created_at) VALUES (?, ?, ?, ?, 'text', ?)",
                (incident_id, claims["user_id"], claims["name"], message, now),
            )
            conn.commit()
        realtime.emit("message_received", {"comm_id": cur.lastrowid, "incident_id": incident_id,
                                           "sender_id": claims["user_id"], "sender_name": claims["name"],
                                           "message": message, "timestamp": now},
                      room=realtime.incident_room(incident_id))
        return {"ok": True, "comm_id": cur.lastrowid}

    @socketio.on("incident_update")
    def on_incident_update(data):
        claims = _claims()
        if not claims or claims["role"] not in ("dispatcher", "admin"):
            return {"ok": False, "error": "forbidden"}
        data = data or {}
        realtime.emit("incident_updated", {"incident_id": data.get("incident_id"), "type": data.get("type"),
                                           "data": data.get("data", {}), "timestamp": utcnow_iso()}, audience="ops")
        return {"ok": True}

    @socketio.on("broadcast_message")
    def on_broadcast(data):
        claims = _claims()
        if not claims or claims["role"] == "citizen":
            return {"ok": False, "error": "forbidden"}
        message = ((data or {}).get("message") or "").strip()[:2000]
        if not message:
            return {"ok": False, "error": "empty"}
        now = utcnow_iso()
        with db() as conn:
            cur = conn.execute(
                "INSERT INTO communications (incident_id, sender_id, sender_name, message, type, created_at) VALUES (NULL, ?, ?, ?, 'broadcast', ?)",
                (claims["user_id"], claims["name"], message, now),
            )
            conn.commit()
        realtime.emit("broadcast_received", {"comm_id": cur.lastrowid, "sender_name": claims["name"],
                                             "sender_id": claims["user_id"], "message": message,
                                             "timestamp": now, "type": "broadcast"}, audience="ops")
        return {"ok": True}
