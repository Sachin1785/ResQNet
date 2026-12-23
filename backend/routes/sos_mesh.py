"""SOS Mesh gateway endpoints.

POST /api/mesh/sync   batch of DTN bundles from a gateway phone (device HMAC signature)
POST /api/sosmesh     single legacy SOS message (same signature), kept as a compatibility shim
Per-bundle ACK statuses (`stored | merged | duplicate | rejected`) feed MultiTierAck on the app.

Contract: docs/openapi/mesh.yaml. Simulator: scripts/mesh_gateway_sim.py.
"""
import hashlib
import json
from typing import Literal, Optional

from flask import Blueprint, jsonify, request
from pydantic import BaseModel, Field, ValidationError, field_validator

from auth.decorators import STAFF, current_user, public, require_auth
from auth.devices import DeviceAuthError, device_error, register_device, verify_signed_request
from database import db
from extensions import limiter
from services.ingest import IngestValidationError, ingest_report

sos_mesh_bp = Blueprint("sos_mesh", __name__)
MAX_BUNDLES = 500
PRIORITY_SEVERITY = {"P0": "critical", "P1": "high", "P2": "medium"}
LEGACY_EMERGENCY = {
    "Medical Emergency": ("medical", "critical"),
    "Fire": ("fire", "critical"),
    "Accident": ("accident", "high"),
    "Crime": ("security", "high"),
    "Natural Disaster": ("natural_disaster", "critical"),
    "Other": ("other", "medium"),
}


class Bundle(BaseModel):
    msg_id: str = Field(min_length=1, max_length=100)
    priority: Literal["P0", "P1", "P2"] = "P0"
    origin_ts: str | int | float
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    type: str = "other"
    severity: Optional[Literal["low", "medium", "high", "critical"]] = None
    name: Optional[str] = Field(default=None, max_length=100)
    text: Optional[str] = Field(default=None, max_length=1000)
    hop_count: int = Field(default=0, ge=0, le=64)
    ttl: int = Field(default=5, ge=0, le=64)
    origin_device_id: Optional[str] = Field(default=None, max_length=100)
    payload_hash: Optional[str] = None
    sig: Optional[str] = None

    @field_validator("type")
    @classmethod
    def _lower(cls, v):
        return v.strip().lower()


def payload_hash(b):
    """sha256 over the fields relays must not change (hop_count/ttl may change in transit)."""
    canonical = f"{b['msg_id']}|{float(b['lat']):.6f}|{float(b['lng']):.6f}|{str(b['type']).lower()}|{b['origin_ts']}"
    return hashlib.sha256(canonical.encode()).hexdigest()


def process_bundle(raw, gateway_id):
    msg_id = str(raw.get("msg_id", "")) if isinstance(raw, dict) else ""
    try:
        b = Bundle.model_validate(raw)
    except ValidationError as exc:
        return {"msg_id": msg_id, "status": "rejected", "reason": exc.errors()[0]["msg"]}
    data = b.model_dump()
    if b.payload_hash and b.payload_hash != payload_hash(data):
        return {"msg_id": b.msg_id, "status": "rejected", "reason": "payload_hash mismatch"}

    with db() as conn:
        seen = conn.execute("SELECT incident_id FROM mesh_bundles WHERE msg_id = ?", (b.msg_id,)).fetchone()
    if seen:
        return {"msg_id": b.msg_id, "status": "duplicate", "incident_id": seen["incident_id"]}

    incident_id, status = None, "stored"
    if b.priority == "P0":  # P1 status / P2 bulk are stored, not turned into incidents
        try:
            result = ingest_report(
                source="mesh",
                type=b.type,
                severity=b.severity or PRIORITY_SEVERITY[b.priority],
                lat=b.lat,
                lng=b.lng,
                title=f"SOS: {b.type.replace('_', ' ').title()}" + (f" - {b.name}" if b.name else ""),
                description=(b.text or "Emergency reported via SOS Bluetooth mesh")
                + f"\n\nMessage ID: {b.msg_id} | hops: {b.hop_count} | gateway: {gateway_id}",
                location_name=f"Mesh location ({b.lat:.4f}, {b.lng:.4f})",
                reporter_device=b.origin_device_id or b.msg_id,
                external_id=b.msg_id,
                payload=data,
            )
        except IngestValidationError as exc:
            return {"msg_id": b.msg_id, "status": "rejected", "reason": str(exc)}
        incident_id = result.incident_id
        status = {"created": "stored", "merged": "merged", "duplicate": "duplicate"}[result.status]

    with db() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO mesh_bundles (msg_id, bundle_hash, origin_device_id, gateway_device_id,
                   priority, hop_count, payload_json, ack_status, incident_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (b.msg_id, payload_hash(data), b.origin_device_id, gateway_id, b.priority, b.hop_count,
             json.dumps(data, default=str), status, incident_id),
        )
        conn.commit()
    return {"msg_id": b.msg_id, "status": status, "incident_id": incident_id}


@sos_mesh_bp.route("/mesh/sync", methods=["POST"])
@public("mesh gateway; authenticated by device HMAC signature")
@limiter.limit("120 per minute")
def mesh_sync():
    try:
        device = verify_signed_request("mesh_gateway")
    except DeviceAuthError as exc:
        return device_error(exc)
    body = request.get_json(silent=True) or {}
    bundles = body.get("bundles")
    if not isinstance(bundles, list) or not bundles:
        return jsonify(success=False, error="bundles must be a non-empty list"), 400
    if len(bundles) > MAX_BUNDLES:
        return jsonify(success=False, error=f"at most {MAX_BUNDLES} bundles per request"), 413
    acks = [process_bundle(b, device["device_id"]) for b in bundles]
    summary = {}
    for a in acks:
        summary[a["status"]] = summary.get(a["status"], 0) + 1
    return jsonify(success=True, gateway_id=device["device_id"], acks=acks, summary=summary)


@sos_mesh_bp.route("/sosmesh", methods=["POST"])
@public("legacy single-message mesh endpoint; device HMAC signature")
@limiter.limit("120 per minute")
def receive_sos_mesh():
    try:
        device = verify_signed_request("mesh_gateway")
    except DeviceAuthError as exc:
        return device_error(exc)
    data = request.get_json(silent=True) or {}
    for field in ("msg_id", "latitude", "longitude", "emergency", "timestamp"):
        if field not in data:
            return jsonify(success=False, error=f"Missing required field: {field}"), 400
    itype, severity = LEGACY_EMERGENCY.get(data["emergency"], ("other", "high"))
    ack = process_bundle(
        {
            "msg_id": data["msg_id"], "priority": "P0", "origin_ts": data["timestamp"],
            "lat": data["latitude"], "lng": data["longitude"], "type": itype, "severity": severity,
            "name": data.get("name"), "text": f"{data['emergency']} reported by {data.get('name', 'unknown')}",
        },
        device["device_id"],
    )
    if ack["status"] == "rejected":
        return jsonify(success=False, error=ack["reason"], msg_id=ack["msg_id"]), 400
    legacy = {"stored": "created", "merged": "merged", "duplicate": "already_exists"}[ack["status"]]
    return jsonify(success=True, status=legacy, incident_id=ack["incident_id"], msg_id=ack["msg_id"]), (
        201 if legacy == "created" else 200
    )


@sos_mesh_bp.route("/mesh/devices", methods=["POST"])
@require_auth(STAFF)
def register_mesh_device():
    data = request.get_json(silent=True) or {}
    device_id = (data.get("device_id") or "").strip()
    if not device_id:
        return jsonify(success=False, error="device_id required"), 400
    with db() as conn:
        secret = register_device(conn, device_id, "mesh_gateway", data.get("name"), current_user()["user_id"])
        conn.commit()
    # The secret is shown once; the gateway app stores it in its keystore.
    return jsonify(success=True, device_id=device_id, secret=secret), 201


@sos_mesh_bp.route("/mesh/devices", methods=["GET"])
@require_auth(STAFF)
def list_mesh_devices():
    with db() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT device_id, kind, name, active, created_at FROM devices WHERE kind = 'mesh_gateway'"
        )]
    return jsonify(success=True, devices=rows)


@sos_mesh_bp.route("/sosmesh/messages", methods=["GET"])
@require_auth(STAFF)
def get_all_sosmesh_messages():
    with db() as conn:
        rows = [dict(r) for r in conn.execute(
            """SELECT m.*, i.title AS incident_title, i.status AS incident_status FROM mesh_bundles m
               LEFT JOIN incidents i ON i.id = m.incident_id ORDER BY m.id DESC LIMIT 1000"""
        )]
    for r in rows:
        r["payload"] = json.loads(r.pop("payload_json") or "{}")
    return jsonify(success=True, all_messages=rows, total_messages=len(rows))


@sos_mesh_bp.route("/sosmesh/messages/<msg_id>", methods=["GET"])
@require_auth(STAFF)
def get_sosmesh_message(msg_id):
    with db() as conn:
        row = conn.execute("SELECT * FROM mesh_bundles WHERE msg_id = ?", (msg_id,)).fetchone()
    if not row:
        return jsonify(success=False, error="Message not found"), 404
    data = dict(row)
    data["payload"] = json.loads(data.pop("payload_json") or "{}")
    return jsonify(success=True, message=data)
