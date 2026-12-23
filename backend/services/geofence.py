"""Server-side geofence and proximity evaluation on each responder location update.

Clients no longer report their own breaches; the server decides and notifies.
A unit is alerted once per zone entry (re-armed after it leaves the zone).
"""
import threading
import time

from config import Config
from utils.geo_utils import calculate_distance

_inside = {}  # personnel_id -> set(zone_id)
_proximity_sent = {}  # personnel_id -> set(incident_id)
_lock = threading.Lock()
MAX_PROXIMITY_ALERTS = 3  # per location update


_cache = {"at": 0.0, "zones": [], "incidents": []}
CACHE_SECONDS = 5.0  # zones / critical incidents change rarely; GPS arrives constantly


def _snapshot(conn):
    now = time.monotonic()
    with _lock:
        if now - _cache["at"] < CACHE_SECONDS:
            return _cache["zones"], _cache["incidents"]
    zones = [dict(r) for r in conn.execute("SELECT * FROM geofence_zones WHERE active = 1")]
    incidents = [
        dict(r)
        for r in conn.execute(
            "SELECT id, title, type, severity, lat, lng FROM incidents WHERE status = 'active' AND severity = 'critical'"
        )
    ]
    with _lock:
        _cache.update(at=now, zones=zones, incidents=incidents)
    return zones, incidents


def invalidate():
    with _lock:
        _cache["at"] = 0.0


def evaluate(conn, personnel_id, lat, lng):
    """Return (entered_zones, nearby_p0_incidents) not yet alerted for this unit."""
    zones, incidents = _snapshot(conn)
    now_inside = {z["id"] for z in zones if calculate_distance(lat, lng, z["lat"], z["lng"]) <= z["radius"]}
    dist = {i["id"]: calculate_distance(lat, lng, i["lat"], i["lng"]) for i in incidents}
    near = {i["id"]: i for i in incidents if dist[i["id"]] <= Config.PROXIMITY_ALERT_RADIUS_METERS}
    with _lock:
        before = _inside.get(personnel_id, set())
        entered = now_inside - before
        _inside[personnel_id] = now_inside
        sent = _proximity_sent.setdefault(personnel_id, set())
        # Only the nearest few new ones: a mass-casualty event must not flood a unit's phone.
        new_ids = sorted((i for i in near if i not in sent), key=dist.get)[:MAX_PROXIMITY_ALERTS]
        new_near = [near[i] for i in new_ids]
        sent.update(new_ids)
    return [z for z in zones if z["id"] in entered], new_near


def reset():
    invalidate()
    with _lock:
        _inside.clear()
        _proximity_sent.clear()
