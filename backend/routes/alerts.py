from flask import Blueprint, jsonify, request

from auth.decorators import ANY, STAFF, current_user, require_auth
from config import Config
from database import db
from services import geofence, realtime
from utils.geo_utils import check_geofence_breach, get_nearby_items

alerts_bp = Blueprint("alerts", __name__)
ZONE_TYPES = ("danger", "evacuation", "restricted", "safe", "staging")


def _err(msg, code=400):
    return jsonify(success=False, error=msg), code


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@alerts_bp.route("/alerts/nearby", methods=["GET"])
@require_auth(ANY)
def get_nearby_alerts():
    lat, lng = request.args.get("lat", type=float), request.args.get("lng", type=float)
    radius = request.args.get("radius", type=float, default=Config.NEARBY_ALERT_RADIUS_METERS)
    if lat is None or lng is None:
        return _err("Missing lat or lng")
    with db() as conn:
        rows = [dict(r) for r in conn.execute(
            """SELECT a.*, i.title AS incident_title, i.type AS incident_type, i.status AS incident_status
               FROM alerts a LEFT JOIN incidents i ON a.incident_id = i.id
               WHERE a.expires_at IS NULL OR julianday(a.expires_at) > julianday('now')"""
        )]
    nearby = get_nearby_items(lat, lng, rows, radius)
    return jsonify(success=True, alerts=nearby, count=len(nearby), user_location={"lat": lat, "lng": lng},
                   radius_meters=radius)


@alerts_bp.route("/alerts", methods=["POST"])
@require_auth(STAFF)
def create_alert():
    data = request.get_json(silent=True) or {}
    for field in ("lat", "lng", "radius", "message", "severity"):
        if data.get(field) in (None, ""):
            return _err(f"Missing required field: {field}")
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO alerts (incident_id, lat, lng, radius, message, severity, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (data.get("incident_id"), data["lat"], data["lng"], data["radius"], data["message"], data["severity"],
             data.get("expires_at")),
        )
        conn.commit()
    realtime.emit("alert_created", {"alert_id": cur.lastrowid,
                                    **{k: data.get(k) for k in ("lat", "lng", "radius", "message", "severity")}},
                  audience="all")
    return jsonify(success=True, alert_id=cur.lastrowid), 201


@alerts_bp.route("/alerts/geofence/check", methods=["POST"])
@require_auth(ANY)
def check_geofence():
    data = request.get_json(silent=True) or {}
    lat, lng = _num(data.get("lat")), _num(data.get("lng"))
    if lat is None or lng is None:
        return _err("Missing lat or lng")
    with db() as conn:
        zones = [dict(r) for r in conn.execute(
            """SELECT g.*, i.title AS incident_title, i.severity AS incident_severity
               FROM geofence_zones g LEFT JOIN incidents i ON g.incident_id = i.id WHERE g.active = 1"""
        )]
    breached = check_geofence_breach(lat, lng, zones)
    alerts = [{
        "title": f"Entering {z['zone_type'].upper()} zone",
        "message": f"You are entering {z['name']}. Please exercise caution.",
        "type": "geofence_alert", "priority": "critical", "zone": z,
    } for z in breached]
    return jsonify(success=True, breached=bool(breached), zones=breached, alerts=alerts, count=len(breached))


@alerts_bp.route("/alerts/geofence", methods=["GET"])
@require_auth(ANY)
def get_geofence_zones():
    active_only = request.args.get("active_only", "true").lower() == "true"
    sql = """SELECT g.*, i.title AS incident_title, i.severity AS incident_severity
             FROM geofence_zones g LEFT JOIN incidents i ON g.incident_id = i.id"""
    with db() as conn:
        zones = [dict(r) for r in conn.execute(sql + (" WHERE g.active = 1" if active_only else ""))]
    for z in zones:
        z["location"] = {"lat": z["lat"], "lng": z["lng"]}
    return jsonify(success=True, zones=zones, count=len(zones))


@alerts_bp.route("/alerts/geofence", methods=["POST"])
@require_auth(STAFF)
def create_geofence_zone():
    data = request.get_json(silent=True) or {}
    for field in ("name", "lat", "lng", "radius", "zone_type"):
        if data.get(field) in (None, ""):
            return _err(f"Missing required field: {field}")
    lat, lng, radius = _num(data["lat"]), _num(data["lng"]), _num(data["radius"])
    if lat is None or lng is None or radius is None or not 10 <= radius <= 50000:
        return _err("lat/lng must be numbers and radius between 10 and 50000 m")
    if data["zone_type"] not in ZONE_TYPES:
        return _err(f"zone_type must be one of {ZONE_TYPES}")
    claims = current_user()
    with db() as conn:
        cur = conn.execute(
            """INSERT INTO geofence_zones (incident_id, name, lat, lng, radius, zone_type, active, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (data.get("incident_id"), data["name"], lat, lng, radius, data["zone_type"],
             1 if data.get("active", True) else 0, claims["user_id"]),
        )
        if data.get("incident_id"):
            conn.execute(
                """INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name)
                   VALUES (?, 'geofence_created', ?, ?, ?)""",
                (data["incident_id"], f"Geofence zone created: {data['name']}", claims["user_id"], claims["name"]),
            )
        conn.commit()
    zone = {"id": cur.lastrowid, "name": data["name"], "lat": lat, "lng": lng, "radius": radius,
            "zone_type": data["zone_type"], "active": 1}
    geofence.invalidate()
    realtime.emit("geofence_updated", {"action": "created", "zone": zone}, audience="all")
    return jsonify(success=True, zone_id=cur.lastrowid, zone=zone), 201


@alerts_bp.route("/alerts/geofence/<int:zone_id>", methods=["PUT"])
@require_auth(STAFF)
def update_geofence_zone(zone_id):
    data = request.get_json(silent=True) or {}
    fields = [f for f in ("name", "lat", "lng", "radius", "zone_type", "active") if f in data]
    if not fields:
        return _err("No fields to update")
    with db() as conn:
        n = conn.execute(
            f"UPDATE geofence_zones SET {', '.join(f + ' = ?' for f in fields)} WHERE id = ?",
            (*[data[f] for f in fields], zone_id),
        ).rowcount
        conn.commit()
    if not n:
        return _err("Zone not found", 404)
    geofence.invalidate()
    realtime.emit("geofence_updated", {"action": "updated", "zone_id": zone_id}, audience="all")
    return jsonify(success=True, zone_id=zone_id)


@alerts_bp.route("/alerts/geofence/<int:zone_id>", methods=["DELETE"])
@require_auth(STAFF)
def delete_geofence_zone(zone_id):
    with db() as conn:
        n = conn.execute("UPDATE geofence_zones SET active = 0 WHERE id = ?", (zone_id,)).rowcount
        conn.commit()
    if not n:
        return _err("Zone not found", 404)
    geofence.invalidate()
    realtime.emit("geofence_updated", {"action": "deleted", "zone_id": zone_id}, audience="all")
    return jsonify(success=True, zone_id=zone_id)
