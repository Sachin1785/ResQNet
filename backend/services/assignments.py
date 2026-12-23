"""Assignment lifecycle: dispatched -> accepted -> en_route -> on_scene -> completed (or declined).

Each assignment row records who sent which unit to which incident and when every step
happened. `personnel.status` / `personnel.assigned_incident_id` mirror the active assignment
so existing UIs keep working.

All functions take an open connection inside the caller's write transaction and return the
events the caller should emit after commit.
"""
import json

from domain.states import (
    ACTIVE_ASSIGNMENT_STATES,
    ASSIGNMENT_TO_PERSONNEL_STATUS,
    ASSIGNMENT_TRANSITIONS,
)
from utils.timeutil import utcnow_iso

STAMP = {
    "accepted": "accepted_at",
    "en_route": "en_route_at",
    "on_scene": "on_scene_at",
    "completed": "completed_at",
    "declined": "declined_at",
    "cancelled": "cancelled_at",
}


class AssignmentError(Exception):
    status_code = 400


class AssignmentConflict(AssignmentError):
    status_code = 409

    def __init__(self, message, conflicts=None):
        super().__init__(message)
        self.conflicts = conflicts or []


def active_for_personnel(conn, personnel_id):
    row = conn.execute(
        f"""SELECT * FROM assignments WHERE personnel_id = ?
            AND state IN ({','.join('?' * len(ACTIVE_ASSIGNMENT_STATES))})
            ORDER BY id DESC LIMIT 1""",
        (personnel_id, *ACTIVE_ASSIGNMENT_STATES),
    ).fetchone()
    return dict(row) if row else None


def create(conn, incident_id, personnel_ids, assigned_by="dispatcher", actor=None, decision_layer=None, meta=None):
    """Assign available units. Raises AssignmentConflict (409) listing units that are not available."""
    incident = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if not incident:
        raise AssignmentError("incident not found")
    if incident["status"] not in ("active", "pending_review"):
        raise AssignmentConflict(f"incident is {incident['status']}")

    people = []
    conflicts = []
    for pid in personnel_ids:
        p = conn.execute("SELECT * FROM personnel WHERE id = ?", (pid,)).fetchone()
        if not p:
            conflicts.append({"personnel_id": pid, "reason": "not found"})
        elif p["status"] != "available" or p["assigned_incident_id"] is not None:
            conflicts.append(
                {
                    "personnel_id": pid,
                    "name": p["name"],
                    "status": p["status"],
                    "assigned_incident_id": p["assigned_incident_id"],
                }
            )
        else:
            people.append(dict(p))
    if conflicts:
        raise AssignmentConflict("some units are not available", conflicts)

    now = utcnow_iso()
    created = []
    events = []
    for p in people:
        cur = conn.execute(
            """INSERT INTO assignments (incident_id, personnel_id, state, assigned_by, decision_layer, dispatched_at)
               VALUES (?, ?, 'dispatched', ?, ?, ?)""",
            (incident_id, p["id"], assigned_by, decision_layer, now),
        )
        conn.execute(
            """UPDATE personnel SET assigned_incident_id = ?, status = 'responding', updated_at = ?
               WHERE id = ? AND status = 'available'""",
            (incident_id, now, p["id"]),
        )
        who = actor.get("name") if actor else ("ResQNet AI" if assigned_by == "ai" else "Dispatcher")
        conn.execute(
            """INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name, metadata, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                incident_id,
                "ai_dispatch" if assigned_by == "ai" else "personnel_assigned",
                f"{p['name']} ({p['role']}) dispatched by {who}",
                actor.get("user_id") if actor else None,
                who,
                json.dumps({"assignment_id": cur.lastrowid, "personnel_id": p["id"], **(meta or {}).get(p["id"], {})}),
                now,
            ),
        )
        created.append(cur.lastrowid)
        events.append(("personnel_assigned", {
            "assignment_id": cur.lastrowid,
            "personnel_id": p["id"],
            "user_id": p["user_id"],
            "incident_id": incident_id,
            "assigned_by": assigned_by,
        }))
        events.append(("personnel_status_updated", {
            "personnel_id": p["id"],
            "user_id": p["user_id"],
            "name": p["name"],
            "status": "responding",
            "assigned_incident_id": incident_id,
        }))
    events.append(("incident_updated", {"incident_id": incident_id, "type": "assignment"}))
    return created, events


def transition(conn, assignment_id, new_state, actor=None, reason=None):
    a = conn.execute("SELECT * FROM assignments WHERE id = ?", (assignment_id,)).fetchone()
    if not a:
        raise AssignmentError("assignment not found")
    a = dict(a)
    if new_state not in ASSIGNMENT_TRANSITIONS.get(a["state"], ()):
        raise AssignmentConflict(f"cannot go from {a['state']} to {new_state}")
    now = utcnow_iso()
    conn.execute(
        f"UPDATE assignments SET state = ?, {STAMP[new_state]} = ?, decline_reason = COALESCE(?, decline_reason) WHERE id = ?",
        (new_state, now, reason, assignment_id),
    )
    p = dict(conn.execute("SELECT * FROM personnel WHERE id = ?", (a["personnel_id"],)).fetchone())
    pstatus = ASSIGNMENT_TO_PERSONNEL_STATUS[new_state]
    if new_state in ACTIVE_ASSIGNMENT_STATES:
        conn.execute(
            "UPDATE personnel SET status = ?, assigned_incident_id = ?, updated_at = ? WHERE id = ?",
            (pstatus, a["incident_id"], now, p["id"]),
        )
    else:
        conn.execute(
            "UPDATE personnel SET status = 'available', assigned_incident_id = NULL, updated_at = ? WHERE id = ?",
            (now, p["id"]),
        )
    label = new_state.replace("_", " ")
    desc = f"{p['name']} {label}" + (f" ({reason})" if reason else "")
    conn.execute(
        """INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name, metadata, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            a["incident_id"],
            f"assignment_{new_state}",
            desc,
            actor.get("user_id") if actor else None,
            actor.get("name") if actor else "System",
            json.dumps({"assignment_id": assignment_id, "personnel_id": p["id"]}),
            now,
        ),
    )
    events = [
        ("assignment_updated", {"assignment_id": assignment_id, "incident_id": a["incident_id"],
                                "personnel_id": p["id"], "state": new_state}),
        ("personnel_status_updated", {
            "personnel_id": p["id"],
            "user_id": p["user_id"],
            "name": p["name"],
            "status": pstatus,
            "assigned_incident_id": a["incident_id"] if new_state in ACTIVE_ASSIGNMENT_STATES else None,
        }),
    ]
    if new_state == "completed":
        events += _maybe_submit_for_review(conn, a["incident_id"], now)
    return events


def _maybe_submit_for_review(conn, incident_id, now):
    """When the last active unit completes, the incident goes to pending_review (no re-dispatch)."""
    still_active = conn.execute(
        f"SELECT COUNT(*) FROM assignments WHERE incident_id = ? AND state IN ({','.join('?' * len(ACTIVE_ASSIGNMENT_STATES))})",
        (incident_id, *ACTIVE_ASSIGNMENT_STATES),
    ).fetchone()[0]
    if still_active:
        return []
    cur = conn.execute(
        "UPDATE incidents SET status = 'pending_review', updated_at = ? WHERE id = ? AND status = 'active'",
        (now, incident_id),
    )
    if not cur.rowcount:
        return []
    conn.execute(
        """INSERT INTO incident_timeline (incident_id, event_type, description, user_name, created_at)
           VALUES (?, 'resolution_submitted', 'All units completed. Awaiting dispatcher review.', 'System', ?)""",
        (incident_id, now),
    )
    return [("incident_updated", {"incident_id": incident_id, "status": "pending_review"})]


def cancel_all_for_incident(conn, incident_id, actor=None):
    events = []
    rows = conn.execute(
        f"SELECT id FROM assignments WHERE incident_id = ? AND state IN ({','.join('?' * len(ACTIVE_ASSIGNMENT_STATES))})",
        (incident_id, *ACTIVE_ASSIGNMENT_STATES),
    ).fetchall()
    for r in rows:
        events += transition(conn, r["id"], "cancelled", actor=actor, reason="incident closed")
    return events


def recently_declined_pairs(conn, minutes):
    rows = conn.execute(
        "SELECT incident_id, personnel_id FROM assignments WHERE state = 'declined' AND julianday(declined_at) >= julianday('now', ?)",
        (f"-{minutes} minutes",),
    ).fetchall()
    return {(r["incident_id"], r["personnel_id"]) for r in rows}


def served_pairs(conn):
    """(incident, personnel) pairs already completed: never send the same unit back."""
    rows = conn.execute("SELECT incident_id, personnel_id FROM assignments WHERE state = 'completed'").fetchall()
    return {(r["incident_id"], r["personnel_id"]) for r in rows}


def apply_personnel_status(conn, personnel_id, status, actor=None):
    """Map a legacy personnel status change onto the assignment lifecycle. Returns events.

    'available' while on a job completes the assignment (the old PWA "Complete" button), which
    sends the incident to pending_review instead of letting the worker re-dispatch it.
    """
    person = conn.execute("SELECT * FROM personnel WHERE id = ?", (personnel_id,)).fetchone()
    if not person:
        raise AssignmentError("personnel not found")
    active = active_for_personnel(conn, personnel_id)
    events = []
    if active:
        path = {
            "en-route": ["en_route"],
            "on-scene": ["on_scene"],
            "available": ["completed"],
            "responding": ["accepted"] if active["state"] == "dispatched" else [],
            "off-duty": ["cancelled"],
        }[status]
        if active["state"] == "dispatched" and path and path[0] in ("on_scene", "completed"):
            path = ["accepted"] + path  # implicit accept for older clients
        for step in path:
            if step != active["state"]:
                events += transition(conn, active["id"], step, actor=actor)
                active["state"] = step
        if status == "off-duty":
            conn.execute("UPDATE personnel SET status = 'off-duty', updated_at = ? WHERE id = ?", (utcnow_iso(), personnel_id))
    else:
        conn.execute("UPDATE personnel SET status = ?, updated_at = ? WHERE id = ?", (status, utcnow_iso(), personnel_id))
        events.append(("personnel_status_updated", {
            "personnel_id": personnel_id, "user_id": person["user_id"], "name": person["name"],
            "status": status, "assigned_incident_id": None,
        }))
    return events
