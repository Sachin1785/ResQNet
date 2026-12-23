"""The single ingestion path used by web, SMS, mesh, voice and IoT reports.

    ingest_report(...) -> IngestResult(status='created'|'merged'|'duplicate', incident_id, ...)

Inside one BEGIN IMMEDIATE transaction:
  1. idempotency check on report_events(source, external_id)
  2. bounding-box prefilter + Haversine: same type, active, within DEDUP_RADIUS_METERS,
     created in the last DEDUP_WINDOW_HOURS -> merge into the nearest one
  3. merge: report_count+1, severity escalation, timeline row
     create: incident row, timeline row, notification row
  4. report_events row, trust recompute
After commit: emit `incident_created` or `incident_merged`.

Holding the write lock from step 1 makes two simultaneous reports of the same event merge
instead of creating two incidents.
"""
import json
import logging
import math
from dataclasses import dataclass, field

from config import Config
from database import write_txn
from domain.states import INCIDENT_TYPES, SEVERITIES, SEVERITY_RANK
from services import realtime, serialize, trust
from utils.geo_utils import calculate_distance, get_bounding_box
from utils.timeutil import utcnow_iso

log = logging.getLogger(__name__)

TYPE_ALIASES = {
    "medical emergency": "medical",
    "ambulance": "medical",
    "crime": "security",
    "police": "security",
    "natural disaster": "natural_disaster",
    "crash": "accident",
    "traffic": "accident",
    "trapped": "rescue",
    "building collapse": "collapse",
    "gas leak": "hazmat",
    "disaster": "natural_disaster",
}


class IngestValidationError(ValueError):
    pass


@dataclass
class IngestResult:
    status: str
    incident_id: int
    report_count: int = 1
    severity_upgraded: bool = False
    trust_state: str = "pending"
    incident: dict = field(default_factory=dict)

    def as_dict(self):
        return {
            "status": self.status,
            "incident_id": self.incident_id,
            "report_count": self.report_count,
            "severity_upgraded": self.severity_upgraded,
            "trust_state": self.trust_state,
            "is_duplicate": self.status != "created",
        }


def normalize_type(value):
    if not value:
        return "other"
    v = str(value).strip().lower().replace("-", "_")
    v = TYPE_ALIASES.get(v.replace("_", " "), v)
    return v if v in INCIDENT_TYPES else "other"


def normalize_severity(value):
    v = str(value or "medium").strip().lower()
    if v not in SEVERITIES:
        raise IngestValidationError(f"severity must be one of {SEVERITIES}")
    return v


def _coord(value, name, lo, hi):
    try:
        f = float(value)
    except (TypeError, ValueError) as exc:
        raise IngestValidationError(f"{name} must be a number") from exc
    if math.isnan(f) or not lo <= f <= hi:
        raise IngestValidationError(f"{name} out of range")
    return f


def reporter_key(source, reporter_id=None, reporter_phone=None, device=None):
    if reporter_id:
        return f"user:{reporter_id}"
    if reporter_phone:
        return f"phone:{reporter_phone}"
    if device:
        return f"{source}:{device}"
    return None


def ingest_report(
    *,
    source,
    type,
    severity,
    lat,
    lng,
    title=None,
    description="",
    location_name="",
    reporter_id=None,
    reporter_phone=None,
    reporter_device=None,
    external_id=None,
    location_confidence="exact",
    victims_count=0,
    system_id_source=None,
    payload=None,
    emit=True,
):
    itype = normalize_type(type)
    sev = normalize_severity(severity)
    lat = _coord(lat, "lat", -90, 90)
    lng = _coord(lng, "lng", -180, 180)
    title = (title or f"{itype.replace('_', ' ').title()} reported via {source}").strip()[:200]
    external_id = str(external_id) if external_id not in (None, "") else None
    rkey = reporter_key(source, reporter_id, reporter_phone, reporter_device)
    now = utcnow_iso()

    with write_txn() as conn:
        if external_id:
            seen = conn.execute(
                "SELECT incident_id FROM report_events WHERE source = ? AND external_id = ?",
                (source, external_id),
            ).fetchone()
            if seen:
                inc = conn.execute("SELECT * FROM incidents WHERE id = ?", (seen["incident_id"],)).fetchone()
                return IngestResult(
                    "duplicate",
                    seen["incident_id"],
                    report_count=inc["report_count"] if inc else 1,
                    trust_state=inc["trust_state"] if inc else "pending",
                    incident=dict(inc) if inc else {},
                )

        min_lat, max_lat, min_lng, max_lng = get_bounding_box(lat, lng, Config.DEDUP_RADIUS_METERS)
        candidates = conn.execute(
            """SELECT * FROM incidents
               WHERE type = ? AND status = 'active'
                 AND julianday(created_at) >= julianday('now', ?)
                 AND lat BETWEEN ? AND ? AND lng BETWEEN ? AND ?""",
            (itype, f"-{Config.DEDUP_WINDOW_HOURS} hours", min_lat, max_lat, min_lng, max_lng),
        ).fetchall()
        nearest, best = None, None
        for c in candidates:
            d = calculate_distance(lat, lng, c["lat"], c["lng"])
            if d <= Config.DEDUP_RADIUS_METERS and (best is None or d < best):
                nearest, best = c, d

        upgraded = False
        if nearest is not None:
            incident_id = nearest["id"]
            count = (nearest["report_count"] or 1) + 1
            new_sev = nearest["severity"]
            if SEVERITY_RANK.get(sev, 0) > SEVERITY_RANK.get(nearest["severity"], 0):
                new_sev, upgraded = sev, True
            victims = max(nearest["victims_count"] or 0, int(victims_count or 0))
            conn.execute(
                """UPDATE incidents SET report_count = ?, severity = ?, victims_count = ?, updated_at = ?
                   WHERE id = ?""",
                (count, new_sev, victims, now, incident_id),
            )
            desc = f"Additional report via {source} ({best:.0f} m away). Total reports: {count}"
            if upgraded:
                desc += f". Severity upgraded {nearest['severity'].upper()} -> {sev.upper()}"
            conn.execute(
                """INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name, created_at)
                   VALUES (?, 'duplicate_report', ?, ?, ?, ?)""",
                (incident_id, desc, reporter_id, source, now),
            )
            status = "merged"
        else:
            cur = conn.execute(
                """INSERT INTO incidents (title, description, type, severity, status, lat, lng,
                       location_name, location_confidence, report_source, reported_by, reporter_phone,
                       victims_count, report_count, system_id_source, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)""",
                (
                    title,
                    description or "",
                    itype,
                    sev,
                    lat,
                    lng,
                    location_name or "",
                    location_confidence,
                    source,
                    reporter_id,
                    reporter_phone,
                    int(victims_count or 0),
                    system_id_source,
                    now,
                    now,
                ),
            )
            incident_id = cur.lastrowid
            conn.execute(
                """INSERT INTO incident_timeline (incident_id, event_type, description, user_id, user_name, created_at)
                   VALUES (?, 'incident_created', ?, ?, ?, ?)""",
                (incident_id, f"Incident reported via {source}: {title}", reporter_id, source, now),
            )
            conn.execute(
                """INSERT INTO notifications (incident_id, title, message, type, priority, created_at)
                   VALUES (?, ?, ?, 'incident_update', ?, ?)""",
                (
                    incident_id,
                    f"New {sev.upper()} incident",
                    title,
                    "critical" if sev == "critical" else "high",
                    now,
                ),
            )
            status = "created"

        conn.execute(
            """INSERT INTO report_events (source, external_id, incident_id, status, reporter_key, payload_json, received_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (source, external_id, incident_id, status, rkey, json.dumps(payload or {}, default=str), now),
        )
        _, trust_state, _ = trust.recompute(conn, incident_id)
        row = dict(conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone())

    result = IngestResult(
        status,
        incident_id,
        report_count=row["report_count"],
        severity_upgraded=upgraded,
        trust_state=trust_state,
        incident=row,
    )
    if emit:
        publish(result)
    log.info("ingest %s", status, extra={"incident_id": incident_id, "source": source})
    return result


def publish(result):
    payload = serialize.incident(result.incident, {"role": "responder"})
    if result.status == "created":
        realtime.emit("incident_created", payload, audience="ops")
        # Citizens only get a refresh hint; their list endpoint decides what they may see.
        realtime.emit("incident_created", {"incident_id": result.incident_id}, room=realtime.ROOM_CITIZENS)
        realtime.emit(
            "notification",
            {
                "incident_id": result.incident_id,
                "title": f"New {payload['severity'].upper()} incident",
                "message": payload["title"],
                "priority": "critical" if payload["severity"] == "critical" else "high",
            },
            audience="ops",
        )
    elif result.status == "merged":
        realtime.emit(
            "incident_merged",
            {**payload, "incident_id": result.incident_id, "severity_upgraded": result.severity_upgraded},
            audience="ops",
        )
