from flask import Blueprint, jsonify, request

from auth.decorators import OPS, current_user, is_staff, require_auth
from database import db, write_txn
from domain.states import ACTIVE_ASSIGNMENT_STATES, PERSONNEL_STATUSES
from services import assignments, realtime, serialize

personnel_bp = Blueprint("personnel", __name__)


def _err(msg, code=400, **extra):
    return jsonify(success=False, error=msg, **extra), code


def _fmt(person):
    p = dict(person)
    if p.get("lat") is not None and p.get("lng") is not None:
        p["location"] = {"lat": p["lat"], "lng": p["lng"]}
    return p


def _is_self(claims, personnel_id):
    return claims.get("pid") is not None and int(claims["pid"]) == int(personnel_id)


def _detail(conn, person, claims):
    p = _fmt(person)
    if p.get("assigned_incident_id"):
        inc = conn.execute("SELECT * FROM incidents WHERE id = ?", (p["assigned_incident_id"],)).fetchone()
        if inc:
            p["assigned_incident"] = serialize.incident(inc, claims)
    p["assignment"] = assignments.active_for_personnel(conn, p["id"])
    return p


@personnel_bp.route("/personnel", methods=["GET"])
@require_auth(OPS)
def get_personnel():
    sql, params = "SELECT * FROM personnel WHERE 1=1", []
    for arg, col in (("status", "status"), ("role", "role"), ("incident_id", "assigned_incident_id")):
        if request.args.get(arg):
            sql += f" AND {col} = ?"
            params.append(request.args.get(arg))
    with db() as conn:
        people = [_fmt(r) for r in conn.execute(sql + " ORDER BY name", params)]
    return jsonify(success=True, personnel=people, count=len(people))


@personnel_bp.route("/personnel/available", methods=["GET"])
@require_auth(OPS)
def get_available_personnel():
    with db() as conn:
        people = [_fmt(r) for r in conn.execute(
            "SELECT * FROM personnel WHERE status = 'available' AND assigned_incident_id IS NULL ORDER BY role, name"
        )]
    return jsonify(success=True, personnel=people, count=len(people))


@personnel_bp.route("/personnel/user/<int:user_id>", methods=["GET"])
@require_auth(OPS)
def get_personnel_by_user(user_id):
    claims = current_user()
    if not is_staff(claims) and claims["user_id"] != user_id:
        return _err("forbidden", 403)
    with db() as conn:
        person = conn.execute("SELECT * FROM personnel WHERE user_id = ?", (user_id,)).fetchone()
        if not person:
            return _err("Personnel record not found for this user", 404)
        return jsonify(success=True, personnel=_detail(conn, person, claims))


@personnel_bp.route("/personnel/<int:personnel_id>", methods=["GET"])
@require_auth(OPS)
def get_personnel_detail(personnel_id):
    with db() as conn:
        person = conn.execute("SELECT * FROM personnel WHERE id = ?", (personnel_id,)).fetchone()
        if not person:
            return _err("Personnel not found", 404)
        return jsonify(success=True, personnel=_detail(conn, person, current_user()))


@personnel_bp.route("/personnel", methods=["POST"])
@require_auth(["admin"])
def create_personnel():
    data = request.get_json(silent=True) or {}
    for field in ("name", "role"):
        if not data.get(field):
            return _err(f"Missing required field: {field}")
    with db() as conn:
        if data.get("user_id") and not conn.execute("SELECT 1 FROM users WHERE id = ?", (data["user_id"],)).fetchone():
            return _err("Linked user not found", 404)
        cur = conn.execute(
            "INSERT INTO personnel (name, role, status, lat, lng, user_id) VALUES (?, ?, 'available', ?, ?, ?)",
            (data["name"], data["role"], data.get("lat"), data.get("lng"), data.get("user_id")),
        )
        conn.commit()
    return jsonify(success=True, personnel_id=cur.lastrowid), 201


@personnel_bp.route("/personnel/<int:personnel_id>/location", methods=["PUT"])
@require_auth(OPS)
def update_personnel_location(personnel_id):
    """REST fallback for GPS. The PWA normally sends `location_update` over Socket.IO."""
    claims = current_user()
    if not is_staff(claims) and not _is_self(claims, personnel_id):
        return _err("forbidden", 403)
    data = request.get_json(silent=True) or {}
    try:
        lat, lng = float(data["lat"]), float(data["lng"])
    except (KeyError, TypeError, ValueError):
        return _err("lat and lng must be numbers")
    from sockets import handle_location  # shared throttled persistence + geofence logic

    ok = handle_location(personnel_id, lat, lng)
    if not ok:
        return _err("Personnel not found", 404)
    return jsonify(success=True, personnel_id=personnel_id, location={"lat": lat, "lng": lng})


@personnel_bp.route("/personnel/<int:personnel_id>/status", methods=["PUT"])
@require_auth(OPS)
def update_personnel_status(personnel_id):
    """Status changes are mapped onto the assignment lifecycle when a unit is on a job."""
    claims = current_user()
    if not is_staff(claims) and not _is_self(claims, personnel_id):
        return _err("forbidden", 403)
    status = (request.get_json(silent=True) or {}).get("status")
    if status not in PERSONNEL_STATUSES:
        return _err(f"status must be one of {PERSONNEL_STATUSES}")
    try:
        with write_txn() as conn:
            events = assignments.apply_personnel_status(conn, personnel_id, status, actor=claims)
    except assignments.AssignmentConflict as exc:
        return _err(str(exc), 409)
    except assignments.AssignmentError as exc:
        return _err(str(exc), 404)
    for name, payload in events:
        realtime.emit(name, payload, audience="ops")
    return jsonify(success=True, personnel_id=personnel_id, status=status)


@personnel_bp.route("/personnel/<int:personnel_id>/assign", methods=["POST"])
@require_auth(["responder"])
def self_assign(personnel_id):
    claims = current_user()
    if not _is_self(claims, personnel_id):
        return _err("responders can only assign themselves", 403)
    incident_id = (request.get_json(silent=True) or {}).get("incident_id")
    if not incident_id:
        return _err("Missing incident_id")
    try:
        with write_txn() as conn:
            ids, events = assignments.create(conn, int(incident_id), [personnel_id], "self", actor=claims)
            events += assignments.transition(conn, ids[0], "accepted", actor=claims)
    except assignments.AssignmentConflict as exc:
        return _err(str(exc), 409, conflicts=exc.conflicts)
    except assignments.AssignmentError as exc:
        return _err(str(exc), 404)
    for name, payload in events:
        realtime.emit(name, payload, audience="ops")
    return jsonify(success=True, personnel_id=personnel_id, incident_id=int(incident_id),
                   assignment_id=ids[0], status="responding")


# ---------------------------------------------------------------- assignments

@personnel_bp.route("/assignments", methods=["GET"])
@require_auth(OPS)
def list_assignments():
    sql, params = """SELECT a.*, p.name AS personnel_name, p.role AS personnel_role, i.title AS incident_title
                     FROM assignments a JOIN personnel p ON p.id = a.personnel_id
                     JOIN incidents i ON i.id = a.incident_id WHERE 1=1""", []
    for arg in ("incident_id", "personnel_id", "state"):
        if request.args.get(arg):
            sql += f" AND a.{arg} = ?"
            params.append(request.args.get(arg))
    if request.args.get("active") == "1":
        sql += f" AND a.state IN ({','.join('?' * len(ACTIVE_ASSIGNMENT_STATES))})"
        params += list(ACTIVE_ASSIGNMENT_STATES)
    with db() as conn:
        rows = [dict(r) for r in conn.execute(sql + " ORDER BY a.id DESC LIMIT 500", params)]
    return jsonify(success=True, assignments=rows, count=len(rows))


@personnel_bp.route("/assignments/<int:assignment_id>/<action>", methods=["POST"])
@require_auth(OPS)
def assignment_action(assignment_id, action):
    target = {"accept": "accepted", "decline": "declined", "en-route": "en_route",
              "on-scene": "on_scene", "complete": "completed", "cancel": "cancelled"}.get(action)
    if not target:
        return _err("unknown action")
    claims = current_user()
    reason = (request.get_json(silent=True) or {}).get("reason")
    try:
        with write_txn() as conn:
            a = conn.execute("SELECT * FROM assignments WHERE id = ?", (assignment_id,)).fetchone()
            if not a:
                return _err("assignment not found", 404)
            if target == "cancelled" and not is_staff(claims):
                return _err("only dispatch can cancel an assignment", 403)
            if not is_staff(claims) and not _is_self(claims, a["personnel_id"]):
                return _err("not your assignment", 403)
            events = assignments.transition(conn, assignment_id, target, actor=claims, reason=reason)
    except assignments.AssignmentConflict as exc:
        return _err(str(exc), 409)
    for name, payload in events:
        realtime.emit(name, payload, audience="ops")
    return jsonify(success=True, assignment_id=assignment_id, state=target)
