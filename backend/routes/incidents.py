import json

from flask import Blueprint, jsonify, request

from auth.decorators import ANY, OPS, STAFF, current_user, is_staff, require_auth
from database import db, write_txn
from domain.states import DISPATCHABLE_TRUST_STATES, INCIDENT_TYPES, SEVERITIES
from extensions import limiter
from services import assignments, jobs, realtime, serialize, trust
from services.ingest import IngestValidationError, ingest_report
from utils.file_utils import UploadRejected, save_file
from utils.timeutil import utcnow_iso

incidents_bp = Blueprint("incidents", __name__)

EDITABLE = ("title", "description", "type", "severity", "lat", "lng", "location_name", "victims_count")
CLOSED = ("resolved", "cancelled")


def _err(msg, code=400, **extra):
    return jsonify(success=False, error=msg, **extra), code


def _can_view(claims, incident):
    if claims["role"] != "citizen":
        return True
    if incident["reported_by"] == claims["user_id"]:
        return True
    return incident["status"] == "active" and incident["trust_state"] in DISPATCHABLE_TRUST_STATES


def _attach_children(conn, incidents, claims):
    if not incidents:
        return incidents
    ids = [i["id"] for i in incidents]
    marks = ",".join("?" * len(ids))
    ops = claims["role"] != "citizen"
    by_id = {i["id"]: i for i in incidents}
    for i in incidents:
        i.update(responders=[], resources=[], attachments=[], attachments_count=0)
    for r in conn.execute(
        f"SELECT id, name, role, status, lat, lng, assigned_incident_id FROM personnel WHERE assigned_incident_id IN ({marks})", ids
    ):
        by_id[r["assigned_incident_id"]]["responders"].append(dict(r))
    for r in conn.execute(
        f"SELECT id, name, type, status, assigned_incident_id FROM resources WHERE assigned_incident_id IN ({marks})", ids
    ):
        by_id[r["assigned_incident_id"]]["resources"].append(dict(r))
    for r in conn.execute(f"SELECT * FROM attachments WHERE incident_id IN ({marks}) ORDER BY created_at DESC", ids):
        inc = by_id[r["incident_id"]]
        inc["attachments_count"] += 1
        if ops or inc.get("reported_by") == claims["user_id"]:
            inc["attachments"].append(serialize.attachment(r))
    return incidents


@incidents_bp.route("/attachments", methods=["GET"])
@require_auth(STAFF)
def get_all_attachments():
    limit = min(request.args.get("limit", 100, type=int), 500)
    with db() as conn:
        rows = conn.execute(
            """SELECT a.*, i.title AS incident_title, i.severity AS incident_severity, i.trust_state
               FROM attachments a JOIN incidents i ON a.incident_id = i.id
               ORDER BY a.created_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    data = [serialize.attachment(r) for r in rows]
    return jsonify(success=True, count=len(data), attachments=data)


@incidents_bp.route("/incidents/<int:incident_id>/attachments", methods=["GET"])
@require_auth(ANY)
def get_incident_attachments(incident_id):
    claims = current_user()
    with db() as conn:
        inc = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if not inc:
            return _err("Incident not found", 404)
        if claims["role"] == "citizen" and inc["reported_by"] != claims["user_id"]:
            return _err("forbidden", 403)
        rows = conn.execute(
            "SELECT * FROM attachments WHERE incident_id = ? ORDER BY created_at DESC", (incident_id,)
        ).fetchall()
    data = [serialize.attachment(r) for r in rows]
    return jsonify(success=True, count=len(data), attachments=data)


@incidents_bp.route("/incidents", methods=["GET"])
@require_auth(ANY)
def get_incidents():
    claims = current_user()
    sql, params = "SELECT * FROM incidents WHERE 1=1", []
    for field in ("status", "severity", "type", "trust_state"):
        if request.args.get(field):
            values = request.args.get(field).split(",")
            sql += f" AND {field} IN ({','.join('?' * len(values))})"
            params += values
    if request.args.get("mine") == "1":
        sql += " AND reported_by = ?"
        params.append(claims["user_id"])
    if claims["role"] == "citizen":
        sql += f" AND ((status = 'active' AND trust_state IN ({','.join('?' * len(DISPATCHABLE_TRUST_STATES))})) OR reported_by = ?)"
        params += [*DISPATCHABLE_TRUST_STATES, claims["user_id"]]
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(min(request.args.get("limit", 500, type=int), 2000))
    with db() as conn:
        incidents = [serialize.incident(r, claims) for r in conn.execute(sql, params)]
        _attach_children(conn, incidents, claims)
    return jsonify(success=True, incidents=incidents, count=len(incidents))


@incidents_bp.route("/incidents/review-queue", methods=["GET"])
@require_auth(STAFF)
def review_queue():
    with db() as conn:
        rows = conn.execute(
            """SELECT * FROM incidents
               WHERE status = 'active' AND dispatchable = 0
                 AND trust_state IN ('pending','unverified','suspected_fraud')
               ORDER BY CASE trust_state WHEN 'suspected_fraud' THEN 0 WHEN 'unverified' THEN 1 ELSE 2 END,
                        CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
                        created_at ASC"""
        ).fetchall()
        incidents = [serialize.incident(r, current_user()) for r in rows]
        _attach_children(conn, incidents, current_user())
        for inc in incidents:
            inc["verifications"] = [dict(v) for v in conn.execute(
                "SELECT model, verdict, score, is_primary, created_at FROM verifications WHERE incident_id = ? ORDER BY id DESC",
                (inc["id"],),
            )]
    return jsonify(success=True, incidents=incidents, count=len(incidents))


@incidents_bp.route("/incidents/<int:incident_id>", methods=["GET"])
@require_auth(ANY)
def get_incident(incident_id):
    claims = current_user()
    with db() as conn:
        row = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if not row or not _can_view(claims, row):
            return _err("Incident not found", 404)
        inc = serialize.incident(row, claims)
        _attach_children(conn, [inc], claims)
        if claims["role"] != "citizen":
            inc["timeline"] = [dict(r) for r in conn.execute(
                "SELECT * FROM incident_timeline WHERE incident_id = ? ORDER BY created_at DESC, id DESC", (incident_id,)
            )]
            inc["communications"] = [dict(r) for r in conn.execute(
                "SELECT * FROM communications WHERE incident_id = ? ORDER BY created_at DESC LIMIT 50", (incident_id,)
            )]
            inc["assignments"] = [dict(r) for r in conn.execute(
                """SELECT a.*, p.name AS personnel_name, p.role AS personnel_role FROM assignments a
                   JOIN personnel p ON p.id = a.personnel_id WHERE a.incident_id = ? ORDER BY a.id""",
                (incident_id,),
            )]
        if is_staff(claims):
            inc["verifications"] = [dict(r) for r in conn.execute(
                "SELECT * FROM verifications WHERE incident_id = ? ORDER BY id DESC", (incident_id,)
            )]
            inc["reports"] = [dict(r) for r in conn.execute(
                "SELECT id, source, status, received_at FROM report_events WHERE incident_id = ? ORDER BY id", (incident_id,)
            )]
    return jsonify(success=True, incident=inc)


@incidents_bp.route("/incidents", methods=["POST"])
@require_auth(ANY)
@limiter.limit("20 per minute")
def create_incident():
    claims = current_user()
    data = request.get_json(silent=True) or {}
    for field in ("type", "severity", "lat", "lng"):
        if data.get(field) in (None, ""):
            return _err(f"Missing required field: {field}")
    source = "dispatcher" if is_staff(claims) else "web"
    try:
        result = ingest_report(
            source=source,
            title=data.get("title"),
            type=data["type"],
            severity=data["severity"],
            lat=data["lat"],
            lng=data["lng"],
            description=data.get("description", ""),
            location_name=data.get("location_name", ""),
            victims_count=data.get("victims_count") or 0,
            reporter_id=claims["user_id"],
            external_id=data.get("client_id"),
            payload={k: data.get(k) for k in ("title", "type", "severity", "lat", "lng", "client_id")},
        )
    except IngestValidationError as exc:
        return _err(str(exc))
    body = {"success": True, **result.as_dict()}
    body["message"] = {
        "created": "Incident created",
        "merged": "Report merged with existing incident",
        "duplicate": "Report already received",
    }[result.status]
    return jsonify(body), 201 if result.status == "created" else 200


@incidents_bp.route("/incidents/<int:incident_id>", methods=["PUT"])
@require_auth(STAFF)
def update_incident(incident_id):
    data = request.get_json(silent=True) or {}
    if data.get("status") in CLOSED:
        return _close(incident_id, "cancel" if data["status"] == "cancelled" else "resolve", data.get("reason", ""))
    fields, params = [], []
    for f in EDITABLE:
        if f in data:
            if f == "severity" and data[f] not in SEVERITIES:
                return _err("invalid severity")
            if f == "type" and data[f] not in INCIDENT_TYPES:
                return _err("invalid type")
            fields.append(f"{f} = ?")
            params.append(data[f])
    if data.get("status") in ("active", "pending_review"):
        fields += ["status = ?", "resolved_at = NULL"]
        params.append(data["status"])
    if not fields:
        return _err("No fields to update")
    claims = current_user()
    with write_txn() as conn:
        if not conn.execute("SELECT 1 FROM incidents WHERE id = ?", (incident_id,)).fetchone():
            return _err("Incident not found", 404)
        conn.execute(
            f"UPDATE incidents SET {', '.join(fields)}, updated_at = ? WHERE id = ?", (*params, utcnow_iso(), incident_id)
        )
        conn.execute(
            "INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name, metadata) VALUES (?, 'incident_updated', ?, ?, ?, ?)",
            (incident_id, f"Updated: {', '.join(k for k in data if k in EDITABLE or k == 'status')}",
             claims["user_id"], claims["name"], json.dumps({k: data[k] for k in data if k in EDITABLE or k == "status"})),
        )
        trust.recompute(conn, incident_id)
    realtime.emit("incident_updated", {"incident_id": incident_id, "type": "edit", "data": data}, audience="ops")
    return jsonify(success=True, incident_id=incident_id)


@incidents_bp.route("/incidents/<int:incident_id>/assign", methods=["POST"])
@require_auth(STAFF)
def assign_resources(incident_id):
    data = request.get_json(silent=True) or {}
    claims = current_user()
    personnel_ids = [int(x) for x in data.get("personnel_ids", [])]
    resource_ids = [int(x) for x in data.get("resource_ids", [])]
    try:
        with write_txn() as conn:
            created, events = (assignments.create(conn, incident_id, personnel_ids, "dispatcher", actor=claims)
                               if personnel_ids else ([], []))
            busy = []
            for rid in resource_ids:
                r = conn.execute("SELECT * FROM resources WHERE id = ?", (rid,)).fetchone()
                if not r or r["status"] != "available" or r["assigned_incident_id"] is not None:
                    busy.append({"resource_id": rid, "status": r["status"] if r else "not found"})
            if busy:
                raise assignments.AssignmentConflict("some resources are not available", busy)
            now = utcnow_iso()
            for rid in resource_ids:
                conn.execute(
                    "UPDATE resources SET assigned_incident_id = ?, status = 'deployed', updated_at = ? WHERE id = ?",
                    (incident_id, now, rid),
                )
            if resource_ids:
                conn.execute(
                    "INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name) VALUES (?, 'resources_assigned', ?, ?, ?)",
                    (incident_id, f"Assigned {len(resource_ids)} resources", claims["user_id"], claims["name"]),
                )
    except assignments.AssignmentConflict as exc:
        return _err(str(exc), 409, conflicts=exc.conflicts)
    except assignments.AssignmentError as exc:
        return _err(str(exc), 404 if "not found" in str(exc) else 400)
    for name, payload in events:
        realtime.emit(name, payload, audience="ops")
    if resource_ids:
        realtime.emit("resource_updated", {"incident_id": incident_id, "resource_ids": resource_ids}, audience="all")
    return jsonify(success=True, assignment_ids=created,
                   assigned={"personnel": personnel_ids, "resources": resource_ids})


@incidents_bp.route("/incidents/<int:incident_id>/upload", methods=["POST"])
@require_auth(ANY)
@limiter.limit("30 per minute")
def upload_attachment(incident_id):
    claims = current_user()
    if "file" not in request.files:
        return _err("No file provided")
    with db() as conn:
        inc = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if not inc:
        return _err("Incident not found", 404)
    if claims["role"] == "citizen" and inc["reported_by"] != claims["user_id"]:
        return _err("You can only add photos to your own reports", 403)
    try:
        info = save_file(request.files["file"], incident_id)
    except UploadRejected as exc:
        return _err(str(exc))
    with write_txn() as conn:
        cur = conn.execute(
            """INSERT INTO attachments (incident_id, filename, filepath, file_type, file_size, uploaded_by, sha256, phash, exif_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (incident_id, info["filename"], info["filepath"], info["file_type"], info["file_size"],
             claims["user_id"], info["sha256"], info["phash"], info["exif_json"]),
        )
        attachment_id = cur.lastrowid
        if info["file_type"] == "image":
            jobs.enqueue(conn, "verify_attachment", {"attachment_id": attachment_id})
        conn.execute(
            "INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name) VALUES (?, 'attachment_added', ?, ?, ?)",
            (incident_id, f"{info['file_type'].title()} uploaded", claims["user_id"], claims["name"]),
        )
        trust.recompute(conn, incident_id)  # a photo removes the no-photo P0 shortcut until verified
        row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
    realtime.emit("incident_updated", {"incident_id": incident_id, "type": "attachment"}, audience="ops")
    att = serialize.attachment(row)
    return jsonify(success=True, attachment_id=attachment_id, file_info=att, attachment=att,
                   verification="queued" if info["file_type"] == "image" else "skipped"), 201


@incidents_bp.route("/incidents/<int:incident_id>/timeline", methods=["GET"])
@require_auth(OPS)
def get_incident_timeline(incident_id):
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM incident_timeline WHERE incident_id = ? ORDER BY created_at DESC, id DESC", (incident_id,)
        ).fetchall()
    timeline = [dict(r) for r in rows]
    return jsonify(success=True, timeline=timeline, count=len(timeline))


@incidents_bp.route("/incidents/<int:incident_id>/timeline", methods=["POST"])
@require_auth(OPS)
def add_timeline_event(incident_id):
    data = request.get_json(silent=True) or {}
    for field in ("event_type", "description"):
        if not data.get(field):
            return _err(f"Missing required field: {field}")
    claims = current_user()
    with db() as conn:
        if not conn.execute("SELECT 1 FROM incidents WHERE id = ?", (incident_id,)).fetchone():
            return _err("Incident not found", 404)
        cur = conn.execute(
            "INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name, metadata) VALUES (?, ?, ?, ?, ?, ?)",
            (incident_id, str(data["event_type"])[:64], str(data["description"])[:2000], claims["user_id"],
             claims["name"], json.dumps(data.get("metadata")) if data.get("metadata") is not None else None),
        )
        conn.commit()
    return jsonify(success=True, timeline_id=cur.lastrowid), 201


@incidents_bp.route("/incidents/<int:incident_id>/trust", methods=["POST"])
@require_auth(STAFF)
def set_trust(incident_id):
    """Dispatcher confirm / reject from the review queue."""
    data = request.get_json(silent=True) or {}
    decision = data.get("decision")
    if decision not in ("confirm", "reject"):
        return _err("decision must be 'confirm' or 'reject'")
    claims = current_user()
    reason = (data.get("reason") or "").strip()
    with write_txn() as conn:
        if not conn.execute("SELECT 1 FROM incidents WHERE id = ?", (incident_id,)).fetchone():
            return _err("Incident not found", 404)
        conn.execute(
            "UPDATE incidents SET trust_override = ?, updated_at = ? WHERE id = ?",
            ("confirmed" if decision == "confirm" else "rejected", utcnow_iso(), incident_id),
        )
        conn.execute(
            "INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name, metadata) VALUES (?, ?, ?, ?, ?, ?)",
            (incident_id, f"dispatcher_{decision}", f"Dispatcher {decision}ed the report" + (f": {reason}" if reason else ""),
             claims["user_id"], claims["name"], json.dumps({"decision": decision, "reason": reason})),
        )
        _, state, dispatchable = trust.recompute(conn, incident_id)
    if decision == "reject":
        _close(incident_id, "cancel", reason or "Rejected as false report")
    realtime.emit("incident_updated", {"incident_id": incident_id, "type": "trust", "trust_state": state,
                                       "dispatchable": dispatchable}, audience="ops")
    return jsonify(success=True, incident_id=incident_id, trust_state=state, dispatchable=dispatchable)


@incidents_bp.route("/incidents/<int:incident_id>/verifications", methods=["GET"])
@require_auth(STAFF)
def get_verifications(incident_id):
    with db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM verifications WHERE incident_id = ? ORDER BY id DESC", (incident_id,)
        )]
    return jsonify(success=True, verifications=rows, count=len(rows))


@incidents_bp.route("/incidents/<int:incident_id>/resolve", methods=["POST"])
@require_auth(OPS)
def resolve_incident(incident_id):
    data = request.get_json(silent=True) or {}
    claims = current_user()
    action = data.get("action", "resolve")
    if action not in ("resolve", "cancel"):
        return _err("action must be resolve or cancel")
    if not is_staff(claims):
        if action == "cancel":
            return _err("only dispatch can cancel an incident", 403)
        return _submit_for_review(incident_id, claims)
    if not data.get("confirm", False) and action != "cancel":
        return _submit_for_review(incident_id, claims)
    return _close(incident_id, action, data.get("reason", ""))


def _submit_for_review(incident_id, claims):
    with write_txn() as conn:
        inc = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if not inc:
            return _err("Incident not found", 404)
        if inc["status"] in CLOSED:
            return _err(f"incident already {inc['status']}", 409)
        conn.execute("UPDATE incidents SET status = 'pending_review', updated_at = ? WHERE id = ?", (utcnow_iso(), incident_id))
        conn.execute(
            "INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name) VALUES (?, 'resolution_submitted', 'Submitted for resolution. Dispatcher review required.', ?, ?)",
            (incident_id, claims["user_id"], claims["name"]),
        )
    realtime.emit("incident_updated", {"incident_id": incident_id, "status": "pending_review", "title": inc["title"]}, audience="ops")
    return jsonify(success=True, message="Incident submitted for review", status="pending_review",
                   released_personnel=0, released_resources=0)


def _close(incident_id, action, reason):
    claims = current_user()
    target = "cancelled" if action == "cancel" else "resolved"
    with write_txn() as conn:
        inc = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        if not inc:
            return _err("Incident not found", 404)
        now = utcnow_iso()
        conn.execute("UPDATE incidents SET status = ?, updated_at = ?, resolved_at = ? WHERE id = ?", (target, now, now, incident_id))
        events = assignments.cancel_all_for_incident(conn, incident_id, actor=claims)
        # Units completed in the old flow may still point at the incident: release them too.
        released = conn.execute(
            "UPDATE personnel SET status = 'available', assigned_incident_id = NULL, updated_at = ? WHERE assigned_incident_id = ?",
            (now, incident_id),
        ).rowcount + len([e for e in events if e[0] == "assignment_updated"])
        res = conn.execute(
            "UPDATE resources SET status = 'available', assigned_incident_id = NULL, updated_at = ? WHERE assigned_incident_id = ?",
            (now, incident_id),
        ).rowcount
        label = "resolved" if target == "resolved" else "cancelled"
        desc = f"Incident {label} by {claims['name'] if claims else 'Dispatch'}." + (f" Reason: {reason}" if reason else "")
        conn.execute(
            "INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name) VALUES (?, ?, ?, ?, ?)",
            (incident_id, f"incident_{target}", desc, claims["user_id"] if claims else None, claims["name"] if claims else "System"),
        )
        msg = f"Incident #{incident_id} ({inc['title']}) has been marked {label.upper()} by Command Dispatch." + (f" Note: {reason}" if reason else "")
        conn.execute(
            "INSERT INTO communications (incident_id, sender_name, message, type) VALUES (?, 'Command Dispatch', ?, 'system')",
            (incident_id, msg),
        )
    for name, payload in events:
        realtime.emit(name, payload, audience="ops")
    realtime.emit("incident_updated", {"incident_id": incident_id, "status": target, "title": inc["title"], "action": target}, audience="all")
    realtime.emit("incident_resolved", {"incident_id": incident_id, "status": target, "title": inc["title"], "action": target,
                                        "message": msg, "reporter_id": inc["reported_by"],
                                        "released_personnel": released, "released_resources": res}, audience="all")
    realtime.emit("communication_received", {"incident_id": incident_id, "sender_name": "Command Dispatch",
                                             "message": msg, "type": "system"}, audience="ops")
    return jsonify(success=True, message=f"Incident {target}", status=target,
                   released_personnel=released, released_resources=res)
