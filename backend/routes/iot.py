"""IoT sensor stream (ESP32 -> Raspberry Pi gateway -> here).

* Nodes must be registered by an admin (POST /iot/configs) and send `X-Device-Key`
  (the node key returned at registration, or the shared gateway IOT_DEVICE_KEY).
  Unknown nodes are rejected; nothing is auto-registered at a default location.
* Threshold breaches go through the single ingestion path (source='iot_sensor'), throttled to
  one ingest per node/alert per minute so a stuck sensor cannot flood the incident table.
"""
import math
import threading
import time

from flask import Blueprint, jsonify, request

from auth.decorators import STAFF, current_user, public, require_auth
from auth.devices import register_device, verify_iot_key
from database import db
from extensions import limiter
from iot_database import get_iot_db_connection
from services import realtime
from services.ingest import ingest_report
from utils.timeutil import parse, utcnow, utcnow_iso

iot_bp = Blueprint("iot", __name__)
INGEST_COOLDOWN_SECONDS = 60
_last_ingest = {}
_lock = threading.Lock()
THRESHOLD_FIELDS = ("threshold_gas", "threshold_temp", "threshold_water", "threshold_accl", "threshold_rain", "threshold_pressure")


def _num(data, key, default=0.0):
    try:
        v = data.get(key, default)
        return float(v) if v is not None else default
    except (TypeError, ValueError):
        return default


def evaluate_thresholds(config, data):
    ax, ay, az = _num(data, "accel_x"), _num(data, "accel_y"), _num(data, "accel_z")
    accl = math.sqrt(ax ** 2 + ay ** 2 + az ** 2)
    gas = _num(data, "ppm") if "ppm" in data else _num(data, "gas_voltage")
    alerts = []
    if gas > config["threshold_gas"]:
        alerts.append(("hazmat", "Gas Leak / Fire Hazard", "critical"))
    if _num(data, "temperature") > config["threshold_temp"]:
        alerts.append(("fire", "Critical High Temperature", "high"))
    if _num(data, "water_level") > config["threshold_water"]:
        alerts.append(("flood", "Flood Detection", "high"))
    if accl > config["threshold_accl"]:
        alerts.append(("earthquake", "Seismic Activity / Earthquake", "critical"))
    if _num(data, "rain_level") > config["threshold_rain"]:
        alerts.append(("natural_disaster", "Heavy Rain Alert", "medium"))
    return alerts, gas, accl, (ax, ay, az)


@iot_bp.route("/iot/stream", methods=["POST"])
@public("IoT gateway; authenticated by X-Device-Key")
@limiter.limit("600 per minute")
def handle_iot_stream():
    data = request.get_json(silent=True) or {}
    system_id = data.get("system_id")
    if not system_id:
        return jsonify(success=False, error="Missing system_id"), 400
    iot_conn = get_iot_db_connection()
    try:
        config = iot_conn.execute("SELECT * FROM iot_configs WHERE system_id = ?", (system_id,)).fetchone()
        if not config:
            return jsonify(success=False, error="unknown node; register it first"), 403
        if not verify_iot_key(system_id):
            return jsonify(success=False, error="invalid device key"), 401
        config = dict(config)
        alerts, gas, accl, (ax, ay, az) = evaluate_thresholds(config, data)
        throttle = 10 if alerts else 120
        last = parse(config["updated_at"]) if config.get("updated_at") else None
        if last is None or (utcnow() - last).total_seconds() >= throttle:
            iot_conn.execute(
                """INSERT INTO iot_logs (system_id, gas, temp, water, accl, pressure, altitude, rain_level, accel_x, accel_y, accel_z, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (system_id, gas, data.get("temperature"), data.get("water_level"), round(accl, 3), data.get("pressure"),
                 data.get("altitude"), data.get("rain_level"), ax, ay, az, utcnow_iso()),
            )
            iot_conn.execute("UPDATE iot_configs SET updated_at = ? WHERE system_id = ?", (utcnow_iso(), system_id))
            iot_conn.commit()
    finally:
        iot_conn.close()

    incident_ids = []
    for itype, title, severity in alerts:
        key = (system_id, title)
        with _lock:
            if time.time() - _last_ingest.get(key, 0) < INGEST_COOLDOWN_SECONDS:
                continue
            _last_ingest[key] = time.time()
        result = ingest_report(
            source="iot_sensor", type=itype, severity=severity, lat=config["lat"], lng=config["lng"],
            title=f"SENSORS: {title} ({system_id})",
            description=f"Automated alert from sensor {system_id} at {config['location_name']}.",
            location_name=config["location_name"], reporter_device=system_id, system_id_source=system_id,
            payload={"reading": data, "alert": title},
        )
        incident_ids.append(result.incident_id)

    realtime.emit("iot_data_stream", {
        "system_id": system_id, "name": config["name"],
        "values": {"gas": gas, "gas_unit": "ppm" if "ppm" in data else "V", "temp": data.get("temperature"),
                   "water": data.get("water_level"), "accl": round(accl, 3), "pressure": data.get("pressure"),
                   "altitude": data.get("altitude"), "rain": data.get("rain_level"),
                   "accel_x": ax, "accel_y": ay, "accel_z": az},
        "alerts": [a[1] for a in alerts],
        "location": {"lat": config["lat"], "lng": config["lng"], "name": config["location_name"]},
        "timestamp": utcnow_iso(),
    }, audience="staff")
    return jsonify(success=True, alerts_triggered=len(alerts), incident_ids=incident_ids)


@iot_bp.route("/iot/configs", methods=["GET"])
@require_auth(STAFF)
def get_iot_configs():
    conn = get_iot_db_connection()
    try:
        configs = [dict(r) for r in conn.execute("SELECT * FROM iot_configs ORDER BY created_at DESC")]
    finally:
        conn.close()
    return jsonify(success=True, configs=configs)


@iot_bp.route("/iot/configs", methods=["POST"])
@require_auth(["admin"])
def update_iot_config():
    """Register or update a node. A new node gets a device key, returned once."""
    data = request.get_json(silent=True) or {}
    system_id = (data.get("system_id") or "").strip()
    if not system_id:
        return jsonify(success=False, error="Missing system_id"), 400
    conn = get_iot_db_connection()
    try:
        exists = conn.execute("SELECT * FROM iot_configs WHERE system_id = ?", (system_id,)).fetchone()
        if not exists and (data.get("lat") is None or data.get("lng") is None):
            return jsonify(success=False, error="lat and lng are required to register a node"), 400
        if exists:
            fields = [f for f in ("name", "lat", "lng", "location_name", *THRESHOLD_FIELDS) if f in data]
            if fields:
                conn.execute(
                    f"UPDATE iot_configs SET {', '.join(f + ' = ?' for f in fields)}, updated_at = ? WHERE system_id = ?",
                    (*[data[f] for f in fields], utcnow_iso(), system_id),
                )
        else:
            conn.execute(
                f"""INSERT INTO iot_configs (system_id, name, lat, lng, location_name, {', '.join(THRESHOLD_FIELDS)})
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (system_id, data.get("name") or f"Node {system_id}", data["lat"], data["lng"], data.get("location_name"),
                 data.get("threshold_gas", 2.5), data.get("threshold_temp", 50.0), data.get("threshold_water", 20.0),
                 data.get("threshold_accl", 15.0), data.get("threshold_rain", 50.0), data.get("threshold_pressure", 1050.0)),
            )
        conn.commit()
    finally:
        conn.close()
    body = {"success": True, "system_id": system_id}
    if not exists or data.get("rotate_key"):
        with db() as mconn:
            body["device_key"] = register_device(mconn, system_id, "iot_node", data.get("name"), current_user()["user_id"])
            mconn.commit()
    return jsonify(body), 201 if not exists else 200


@iot_bp.route("/iot/logs/<system_id>", methods=["GET"])
@require_auth(STAFF)
def get_iot_logs(system_id):
    limit = min(request.args.get("limit", 100, type=int), 1000)
    conn = get_iot_db_connection()
    try:
        logs = [dict(r) for r in conn.execute(
            "SELECT * FROM iot_logs WHERE system_id = ? ORDER BY timestamp DESC LIMIT ?", (system_id, limit)
        )]
    finally:
        conn.close()
    return jsonify(success=True, logs=logs)
