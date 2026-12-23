"""Geocoding via Nominatim with proper URL encoding, country scoping and a small cache.

Returns None when a place cannot be found. Callers must NOT substitute a default city:
an SMS with an unknown location goes to the "needs location" flow instead.
"""
import logging
import threading
import time

import requests

from config import Config

log = logging.getLogger(__name__)
_cache = {}
_lock = threading.Lock()
_last_call = [0.0]
CACHE_TTL = 24 * 3600
MIN_INTERVAL = 1.0  # Nominatim usage policy: max 1 request/second


def geocode(place):
    if not place or not place.strip():
        return None
    key = place.strip().lower()
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[1] < CACHE_TTL:
            return hit[0]
    query = place if Config.DEFAULT_CITY.lower() in key else f"{place}, {Config.DEFAULT_CITY}"
    try:
        with _lock:
            wait = MIN_INTERVAL - (time.time() - _last_call[0])
            if wait > 0:
                time.sleep(wait)
            _last_call[0] = time.time()
        resp = requests.get(
            Config.NOMINATIM_URL,
            params={"q": query, "format": "json", "limit": 1, "countrycodes": Config.GEOCODE_COUNTRY_CODES},
            headers={"User-Agent": Config.GEOCODER_USER_AGENT},
            timeout=5,
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        log.warning("geocoding failed: %s", exc)
        return None
    result = None
    if data:
        result = {
            "lat": float(data[0]["lat"]),
            "lng": float(data[0]["lon"]),
            "display_name": data[0].get("display_name", place),
        }
    with _lock:
        _cache[key] = (result, time.time())
    return result


def clear_cache():
    with _lock:
        _cache.clear()
