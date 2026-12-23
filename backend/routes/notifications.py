from flask import Blueprint, jsonify, request

from auth.decorators import ANY, STAFF, current_user, require_auth
from database import db
from services import realtime

notifications_bp = Blueprint("notifications", __name__)


@notifications_bp.route("/notifications", methods=["GET"])
@require_auth(ANY)
def get_notifications():
    claims = current_user()
    limit = min(request.args.get("limit", type=int, default=50), 200)
    with db() as conn:
        rows = [dict(r) for r in conn.execute(
            """SELECT * FROM notifications WHERE user_id = ? OR user_id IS NULL
               ORDER BY created_at DESC, id DESC LIMIT ?""",
            (claims["user_id"], limit),
        )]
    if claims["role"] == "citizen":  # broadcast incident notifications are for operations staff
        rows = [r for r in rows if r["user_id"] == claims["user_id"] or r["type"] == "public_alert"]
    unread = sum(1 for n in rows if not n["read_status"])
    return jsonify(success=True, notifications=rows, count=len(rows), unread_count=unread)


@notifications_bp.route("/notifications/<int:notification_id>/read", methods=["PUT"])
@require_auth(ANY)
def mark_read(notification_id):
    with db() as conn:
        conn.execute("UPDATE notifications SET read_status = 1 WHERE id = ?", (notification_id,))
        conn.commit()
    return jsonify(success=True, notification_id=notification_id)


@notifications_bp.route("/notifications/broadcast", methods=["POST"])
@require_auth(STAFF)
def broadcast_notification():
    data = request.get_json(silent=True) or {}
    if not data.get("title") or not data.get("message"):
        return jsonify(success=False, error="title and message are required"), 400
    public = bool(data.get("public"))
    with db() as conn:
        cur = conn.execute(
            "INSERT INTO notifications (incident_id, title, message, type, priority) VALUES (?, ?, ?, ?, ?)",
            (data.get("incident_id"), data["title"], data["message"],
             "public_alert" if public else "incident_update", data.get("priority", "medium")),
        )
        conn.commit()
    note = {"id": cur.lastrowid, "title": data["title"], "message": data["message"],
            "priority": data.get("priority", "medium"), "incident_id": data.get("incident_id")}
    realtime.emit("notification", note, audience="all" if public else "ops")
    return jsonify(success=True, notification=note), 201
