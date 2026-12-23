"""Test harness: temp SQLite per test, Flask + Socket.IO test clients, tokens per role.

Gemini and Nominatim are always mocked; no test touches the network.
"""
import io
import os
import sys

os.environ.update({
    "RESQNET_ENV": "test",
    "SECRET_KEY": "test-secret-key-not-for-production-0123456789",
    "TWILIO_AUTH_TOKEN": "twilio-test-token",
    "TWILIO_VALIDATE": "1",
    "JOB_WORKER_ENABLED": "0",
    "RATELIMIT_ENABLED": "0",
    "INTERNAL_EMIT_SECRET": "internal-test-secret",
    "IOT_DEVICE_KEY": "gateway-test-key",
    "RESQNET_SEED_PASSWORD": "Seed-Pass-123",
    "RESQNET_DISABLE_MODULE2": "1",
    "PASSWORD_HASH_METHOD": "pbkdf2:sha256:1000",
    "GEMINI_API_KEY": "",
    "GOOGLE_API_KEY": "",
})
os.environ.pop("REDIS_URL", None)
BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)

import pytest  # noqa: E402
from PIL import Image  # noqa: E402

import app as app_module  # noqa: E402
from ai import matcher as matcher_rt  # noqa: E402
from config import Config  # noqa: E402
from database import init_db, seed_sample_data  # noqa: E402
from iot_database import init_iot_db  # noqa: E402
from services import geocode, geofence, realtime  # noqa: E402

SEED_PASSWORD = "Seed-Pass-123"
MUMBAI = (19.0760, 72.8777)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "DATABASE_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(Config, "IOT_DATABASE_PATH", str(tmp_path / "iot.db"))
    monkeypatch.setattr(Config, "UPLOAD_FOLDER", str(tmp_path / "uploads"))
    os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)
    init_db()
    seed_sample_data()
    init_iot_db()
    realtime.clear_sent()
    geofence.reset()
    geocode.clear_cache()
    matcher_rt.reset()
    import sockets

    sockets.persisted_count_reset()
    from routes import iot

    iot._last_ingest.clear()
    # Never call the network.
    monkeypatch.setattr("services.geocode.requests.get", _no_network)
    monkeypatch.setattr(
        "utils.ai_utils.ai_handler.verify_incident_photo",
        lambda *a, **k: {"success": False, "transient": False, "error": "AI not configured"},
    )
    yield


def _no_network(*a, **k):
    raise AssertionError("network call in tests")


@pytest.fixture
def app():
    return app_module.app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def socketio():
    return app_module.socketio


def login(client, username, password=SEED_PASSWORD):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


@pytest.fixture
def tokens(client):
    out = {}
    for name in ("admin", "user1", "responder1", "responder2", "responder3"):
        out[name] = login(client, name)
    r = client.post("/api/auth/register", json={"username": "citizen1", "password": "Citizen-Pass-1", "name": "Asha"})
    assert r.status_code == 201
    out["citizen"] = r.get_json()
    r = client.post("/api/auth/register", json={"username": "citizen2", "password": "Citizen-Pass-2", "name": "Ravi"})
    out["citizen2"] = r.get_json()
    return out


@pytest.fixture
def headers(tokens):
    def h(name):
        return {"Authorization": f"Bearer {tokens[name]['access_token']}"}

    return h


def report(client, hdrs, lat=MUMBAI[0], lng=MUMBAI[1], **kw):
    body = {"title": "Building fire", "type": "fire", "severity": "high", "lat": lat, "lng": lng}
    body.update(kw)
    return client.post("/api/incidents", json=body, headers=hdrs)


def jpeg_bytes(color=(200, 40, 40), size=(64, 48), exif=None, pattern=None):
    img = Image.new("RGB", size, color)
    if pattern:
        px = img.load()
        for x in range(size[0]):
            for y in range(size[1]):
                px[x, y] = pattern(x, y)
    buf = io.BytesIO()
    kwargs = {"exif": exif} if exif is not None else {}
    img.save(buf, "JPEG", **kwargs)
    buf.seek(0)
    return buf


def set_personnel_location(personnel_id, lat, lng):
    from database import db

    with db() as conn:
        conn.execute("UPDATE personnel SET lat = ?, lng = ? WHERE id = ?", (lat, lng, personnel_id))
        conn.commit()


def query(sql, params=()):
    from database import db

    with db() as conn:
        return [dict(r) for r in conn.execute(sql, params)]
