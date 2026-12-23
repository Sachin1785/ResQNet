"""Device authentication for machine-to-machine endpoints.

Mesh gateways sign each request body:

    X-Device-Id:  <device_id registered by a dispatcher>
    X-Timestamp:  <unix seconds>
    X-Signature:  hex(HMAC_SHA256(secret, f"{timestamp}.{raw_body}"))

IoT nodes send `X-Device-Key`, which must equal the node's registered key or the shared
gateway key (IOT_DEVICE_KEY) — and the node must already be registered by an admin.

HMAC with a per-device secret is the interim step from the plan; Ed25519 device keys are the
target (the secret would then never need to be stored server-side).
"""
import hashlib
import hmac
import secrets
import time

from flask import jsonify, request

from config import Config
from database import db


class DeviceAuthError(Exception):
    pass


def new_device_secret():
    return secrets.token_urlsafe(32)


def register_device(conn, device_id, kind, name=None, registered_by=None, secret=None):
    secret = secret or new_device_secret()
    conn.execute(
        """INSERT INTO devices (device_id, kind, secret, name, registered_by, active)
           VALUES (?, ?, ?, ?, ?, 1)
           ON CONFLICT(device_id) DO UPDATE SET secret=excluded.secret, name=excluded.name,
               kind=excluded.kind, active=1""",
        (device_id, kind, secret, name, registered_by),
    )
    return secret


def get_device(device_id, kind):
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM devices WHERE device_id = ? AND kind = ? AND active = 1", (device_id, kind)
        ).fetchone()
        return dict(row) if row else None


def sign(secret, timestamp, body: bytes):
    msg = str(timestamp).encode() + b"." + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def verify_signed_request(kind="mesh_gateway"):
    device_id = request.headers.get("X-Device-Id", "")
    signature = request.headers.get("X-Signature", "")
    timestamp = request.headers.get("X-Timestamp", "")
    if not (device_id and signature and timestamp):
        raise DeviceAuthError("missing device signature headers")
    try:
        ts = int(timestamp)
    except ValueError as exc:
        raise DeviceAuthError("bad timestamp") from exc
    if abs(time.time() - ts) > Config.DEVICE_SIGNATURE_MAX_SKEW_SECONDS:
        raise DeviceAuthError("timestamp outside allowed skew")
    device = get_device(device_id, kind)
    if not device:
        raise DeviceAuthError("unknown device")
    expected = sign(device["secret"], ts, request.get_data(cache=True))
    if not hmac.compare_digest(expected, signature):
        raise DeviceAuthError("bad signature")
    return device


def verify_iot_key(system_id):
    """Returns True if the X-Device-Key header authorises this (already registered) node."""
    key = request.headers.get("X-Device-Key", "")
    if not key:
        return False
    device = get_device(system_id, "iot_node")
    if device and hmac.compare_digest(device["secret"], key):
        return True
    shared = Config.IOT_DEVICE_KEY
    return bool(shared) and hmac.compare_digest(shared, key)


def device_error(exc):
    return jsonify(success=False, error=f"device auth failed: {exc}"), 401
