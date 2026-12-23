from flask import Blueprint, jsonify, request

from auth.decorators import OPS, current_user, is_staff, require_auth
from database import db
from domain.states import ACTIVE_ASSIGNMENT_STATES
from services import realtime
from utils.timeutil import utcnow_iso

comms_bp = Blueprint("comms", __name__)


def can_access_incident_chat(conn, claims, incident_id):
    """Dispatch, or a responder with an active assignment on this incident."""
    if is_staff(claims):
        return True
    if claims["role"] != "responder" or claims.get("pid") is None:
        return False
    row = conn.execute(
        f"""SELECT 1 FROM assignments WHERE incident_id = ? AND personnel_id = ?
            AND state IN ({','.join('?' * len(ACTIVE_ASSIGNMENT_STATES))})""",
        (incident_id, claims["pid"], *ACTIVE_ASSIGNMENT_STATES),
    ).fetchone()
    return row is not None


@comms_bp.route("/comms/incident/<int:incident_id>", methods=["GET"])
@require_auth(OPS)
def get_incident_comms(incident_id):
    limit = min(request.args.get("limit", type=int, default=100), 500)
    with db() as conn:
        if not can_access_incident_chat(conn, current_user(), incident_id):
            return jsonify(success=False, error="forbidden"), 403
        comms = [dict(r) for r in conn.execute(
            "SELECT * FROM communications WHERE incident_id = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (incident_id, limit),
        )]
    return jsonify(success=True, communications=comms, count=len(comms))


@comms_bp.route("/comms", methods=["POST"])
@require_auth(OPS)
def send_message():
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()[:2000]
    incident_id = data.get("incident_id")
    if not incident_id or not message:
        return jsonify(success=False, error="incident_id and message are required"), 400
    claims = current_user()
    now = utcnow_iso()
    with db() as conn:
        if not can_access_incident_chat(conn, claims, incident_id):
            return jsonify(success=False, error="forbidden"), 403
        cur = conn.execute(
            """INSERT INTO communications (incident_id, sender_id, sender_name, message, type, created_at)
               VALUES (?, ?, ?, ?, 'text', ?)""",
            (incident_id, claims["user_id"], claims["name"], message, now),
        )
        conn.commit()
    payload = {"comm_id": cur.lastrowid, "incident_id": incident_id, "sender_id": claims["user_id"],
               "sender_name": claims["name"], "message": message, "timestamp": now}
    realtime.emit("message_received", payload, room=realtime.incident_room(incident_id))
    return jsonify(success=True, comm_id=cur.lastrowid, created_at=now), 201


@comms_bp.route("/comms/<int:comm_id>/read", methods=["PUT"])
@require_auth(OPS)
def mark_message_read(comm_id):
    with db() as conn:
        conn.execute("UPDATE communications SET read_status = 1 WHERE id = ?", (comm_id,))
        conn.commit()
    return jsonify(success=True, comm_id=comm_id)


@comms_bp.route("/comms/unread", methods=["GET"])
@require_auth(OPS)
def get_unread_messages():
    incident_id = request.args.get("incident_id", type=int)
    sql, params = "SELECT * FROM communications WHERE read_status = 0", []
    if incident_id:
        sql += " AND incident_id = ?"
        params.append(incident_id)
    with db() as conn:
        comms = [dict(r) for r in conn.execute(sql + " ORDER BY created_at DESC LIMIT 200", params)]
    return jsonify(success=True, communications=comms, count=len(comms))


@comms_bp.route("/comms/broadcast", methods=["GET"])
@require_auth(OPS)
def get_broadcast_messages():
    limit = min(request.args.get("limit", type=int, default=100), 500)
    with db() as conn:
        comms = [dict(r) for r in conn.execute(
            """SELECT * FROM communications WHERE incident_id IS NULL AND type = 'broadcast'
               ORDER BY created_at DESC LIMIT ?""",
            (limit,),
        )]
    return jsonify(success=True, communications=comms, count=len(comms))
