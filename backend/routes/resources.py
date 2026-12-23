from flask import Blueprint, jsonify, request

from auth.decorators import ANY, OPS, STAFF, require_auth
from database import db
from services import realtime

resources_bp = Blueprint("resources", __name__)
FIELDS = ("name", "type", "status", "lat", "lng", "is_public", "assigned_incident_id")


@resources_bp.route("/resources", methods=["GET"])
@require_auth(OPS)
def get_resources():
    sql, params = "SELECT * FROM resources WHERE 1=1", []
    for arg in ("status", "type"):
        if request.args.get(arg):
            sql += f" AND {arg} = ?"
            params.append(request.args.get(arg))
    if request.args.get("is_public") is not None:
        sql += " AND is_public = ?"
        params.append(1 if request.args.get("is_public").lower() == "true" else 0)
    with db() as conn:
        rows = [dict(r) for r in conn.execute(sql, params)]
    return jsonify(success=True, count=len(rows), resources=rows)


@resources_bp.route("/resources/public", methods=["GET"])
@require_auth(ANY)
def get_public_resources():
    with db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, name, type, status, lat, lng, is_public FROM resources WHERE is_public = 1 AND status != 'maintenance'"
        )]
    return jsonify(success=True, count=len(rows), resources=rows)


@resources_bp.route("/resources", methods=["POST"])
@require_auth(STAFF)
def create_resource():
    data = request.get_json(silent=True) or {}
    if not data.get("name") or not data.get("type"):
        return jsonify(success=False, error="Missing required fields"), 400
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO resources (name, type, status, lat, lng, is_public) VALUES (?, ?, ?, ?, ?, ?)",
            (data["name"], data["type"], data.get("status", "available"), data.get("lat", 0), data.get("lng", 0),
             1 if data.get("is_public") else 0),
        )
        conn.commit()
    realtime.emit("resource_updated", {"resource_id": cur.lastrowid, "action": "created"}, audience="all")
    return jsonify(success=True, id=cur.lastrowid, message="Resource created successfully"), 201


@resources_bp.route("/resources/<int:resource_id>", methods=["PUT"])
@require_auth(STAFF)
def update_resource(resource_id):
    data = request.get_json(silent=True) or {}
    fields = [f for f in FIELDS if f in data]
    if not fields:
        return jsonify(success=False, error="No valid fields to update"), 400
    with db() as conn:
        n = conn.execute(
            f"""UPDATE resources SET {', '.join(f + ' = ?' for f in fields)},
                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id = ?""",
            (*[data[f] for f in fields], resource_id),
        ).rowcount
        conn.commit()
    if not n:
        return jsonify(success=False, error="Resource not found"), 404
    realtime.emit("resource_updated", {"resource_id": resource_id, "action": "updated"}, audience="all")
    return jsonify(success=True, message="Resource updated")
