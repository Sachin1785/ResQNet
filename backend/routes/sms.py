"""Twilio SMS webhook.

* Requests must carry a valid X-Twilio-Signature (TwilioRequestValidator). Set TRUST_PROXY=1
  behind ngrok/Caddy so the URL Twilio signed matches what Flask sees.
* MessageSid is the idempotency key: Twilio retries never create a second incident.
* A message whose location cannot be geocoded is parked as `needs_location` and the sender is
  asked for a landmark. The reply completes the report. There is no default city fallback.
* `STATUS <incident id>` returns the status of an incident reported from the same number.
"""
import json
import re

from flask import Blueprint, Response, request
from twilio.request_validator import RequestValidator
from twilio.twiml.messaging_response import MessagingResponse

from auth.decorators import public
from config import Config
from database import db
from extensions import limiter
from services.geocode import geocode
from services.ingest import ingest_report
from utils.timeutil import utcnow_iso

sms_bp = Blueprint("sms", __name__)
PENDING_WINDOW_MINUTES = 30

TYPE_KEYWORDS = [
    ("fire", ["fire", "smoke", "burning", "aag", "aagi", "jal raha", "jalat"]),
    ("flood", ["flood", "waterlogging", "baadh", "badh", "pur ", "paani bhar", "pani bhar"]),
    ("earthquake", ["earthquake", "tremor", "bhukamp", "bhookamp", "bhukamp"]),
    ("collapse", ["collapse", "building fell", "imarat gir", "building gir"]),
    ("accident", ["accident", "crash", "collision", "apghat", "durghatna", "takkar"]),
    ("medical", ["medical", "ambulance", "sick", "injured", "unconscious", "heart attack", "zakhmi", "behosh", "bimar"]),
    ("rescue", ["rescue", "trapped", "stuck", "phase", "fasa", "adakla"]),
    ("security", ["robbery", "theft", "assault", "fight", "chori", "maar peet"]),
]
HIGH_WORDS = ["urgent", "critical", "dying", "trapped", "huge", "help me", "bachao", "madad", "jaldi", "emergency", "turant"]
LOW_WORDS = ["small", "minor", "chhota", "thoda"]
LOCATION_MARKERS = [" at ", " near ", " in ", " opposite ", " behind ", " ke paas ", " jawal ", " mein "]


def _twiml(text):
    resp = MessagingResponse()
    resp.message(text)
    return Response(str(resp), mimetype="application/xml")


def _signature_ok():
    if not Config.TWILIO_VALIDATE:
        return True
    if not Config.TWILIO_AUTH_TOKEN:
        return False  # fail closed
    validator = RequestValidator(Config.TWILIO_AUTH_TOKEN)
    return validator.validate(request.url, request.form.to_dict(), request.headers.get("X-Twilio-Signature", ""))


def parse_sms_content(body):
    text = f" {body.lower()} "
    incident_type = "general"
    for itype, words in TYPE_KEYWORDS:
        if any(w in text for w in words):
            incident_type = itype
            break
    severity = "medium"
    if any(w in text for w in HIGH_WORDS):
        severity = "high"
    elif any(w in text for w in LOW_WORDS):
        severity = "low"
    location = None
    lowered = f" {body} "
    for marker in LOCATION_MARKERS:
        idx = lowered.lower().find(marker)
        if idx >= 0:
            location = re.split(r"[.,;!\n]", lowered[idx + len(marker):], maxsplit=1)[0].strip()
            if location:
                break
    return {
        "type": incident_type,
        "severity": severity,
        "location_name": location,
        "title": f"SMS: {incident_type.replace('_', ' ').capitalize()} report",
        "description": body.strip(),
    }


def _status_reply(from_number, incident_id):
    with db() as conn:
        row = conn.execute(
            "SELECT id, status, report_count FROM incidents WHERE id = ? AND reporter_phone = ?",
            (incident_id, from_number),
        ).fetchone()
        assigned = conn.execute(
            "SELECT COUNT(*) FROM assignments WHERE incident_id = ? AND state IN ('dispatched','accepted','en_route','on_scene')",
            (incident_id,),
        ).fetchone()[0]
    if not row:
        return _twiml(f"No report #{incident_id} found for this number.")
    return _twiml(f"Incident #{row['id']}: {row['status'].replace('_', ' ')}. Units assigned: {assigned}.")


def _pending_for(conn, from_number):
    return conn.execute(
        """SELECT * FROM report_events WHERE source = 'sms' AND status = 'needs_location' AND reporter_key = ?
           AND julianday(received_at) >= julianday('now', ?) ORDER BY id DESC LIMIT 1""",
        (f"phone:{from_number}", f"-{PENDING_WINDOW_MINUTES} minutes"),
    ).fetchone()


@sms_bp.route("/sms/webhook", methods=["POST"])
@public("Twilio webhook; authenticated by X-Twilio-Signature")
@limiter.limit("30 per minute")
def sms_webhook():
    if not _signature_ok():
        return Response("invalid signature", status=403)
    body = (request.values.get("Body") or "").strip()
    from_number = request.values.get("From", "unknown")
    sid = request.values.get("MessageSid")
    if not body:
        return _twiml("Please describe the emergency and its location, e.g. 'Fire at Andheri station'.")

    m = re.fullmatch(r"status\s+#?(\d+)", body.strip(), flags=re.IGNORECASE)
    if m:
        return _status_reply(from_number, int(m.group(1)))

    with db() as conn:
        if sid and conn.execute(
            "SELECT 1 FROM report_events WHERE source = 'sms' AND external_id = ?", (sid,)
        ).fetchone():
            return _twiml("Report already received.")
        pending = _pending_for(conn, from_number)

    if pending:  # this message should be the landmark we asked for
        original = json.loads(pending["payload_json"])
        place = geocode(body)
        if not place:
            return _twiml("Sorry, we still could not find that place. Reply with a well-known landmark, road or station name.")
        parsed = {**original, "location_name": body}
        result = _ingest(parsed, place, from_number, sid)
        with db() as conn:
            conn.execute(
                "UPDATE report_events SET status = 'located', incident_id = ? WHERE id = ?",
                (result.incident_id, pending["id"]),
            )
            conn.commit()
        return _reply_for(result)

    parsed = parse_sms_content(body)
    place = geocode(parsed["location_name"]) if parsed["location_name"] else None
    if not place:
        with db() as conn:
            conn.execute(
                """INSERT INTO report_events (source, external_id, status, reporter_key, payload_json, received_at)
                   VALUES ('sms', ?, 'needs_location', ?, ?, ?)""",
                (sid, f"phone:{from_number}", json.dumps(parsed), utcnow_iso()),
            )
            conn.commit()
        return _twiml("Report received but we need your location. Reply with the nearest landmark, road or station.")
    return _reply_for(_ingest(parsed, place, from_number, sid))


def _ingest(parsed, place, from_number, sid):
    return ingest_report(
        source="sms",
        title=parsed["title"],
        type=parsed["type"],
        severity=parsed["severity"],
        lat=place["lat"],
        lng=place["lng"],
        description=parsed["description"],
        location_name=parsed.get("location_name") or place["display_name"],
        location_confidence="geocoded",
        reporter_phone=from_number,
        external_id=sid,
        payload={"parsed": parsed, "geocoded": place},
    )


def _reply_for(result):
    if result.status == "created":
        return _twiml(f"Report received. Incident #{result.incident_id} created. Reply 'STATUS {result.incident_id}' for updates.")
    if result.status == "merged":
        return _twiml(f"Report added to incident #{result.incident_id} ({result.report_count} reports). Help is being coordinated.")
    return _twiml("Report already received.")
