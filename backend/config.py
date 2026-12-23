"""Application configuration. Every value can be overridden with an environment variable.

See `backend/.env.example` for the full list. Nothing secret has a usable default.
"""
import os
import secrets

from dotenv import load_dotenv

load_dotenv()


def _bool(name, default=False):
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _list(name, default):
    raw = os.getenv(name)
    if not raw:
        return list(default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _floats(name, default):
    raw = os.getenv(name)
    if not raw:
        return tuple(default)
    return tuple(float(x) for x in raw.split(","))


BASE_DIR = os.path.abspath(os.path.dirname(__file__))
ENV = os.getenv("RESQNET_ENV", "development").lower()  # development | test | production


def _secret_key():
    key = os.getenv("SECRET_KEY")
    if key:
        return key
    if ENV == "production":
        raise RuntimeError("SECRET_KEY must be set when RESQNET_ENV=production")
    # Dev/test only: random per process, so tokens do not survive a restart.
    return secrets.token_urlsafe(48)


class Config:
    BASE_DIR = BASE_DIR
    ENV = ENV

    # Storage
    DATABASE_PATH = os.getenv("DATABASE_PATH", os.path.join(BASE_DIR, "crisis_management.db"))
    IOT_DATABASE_PATH = os.getenv("IOT_DATABASE_PATH", os.path.join(BASE_DIR, "iot_sensors.db"))
    UPLOAD_FOLDER = os.getenv("UPLOAD_FOLDER", os.path.join(BASE_DIR, "uploads"))
    MAX_CONTENT_LENGTH = int(os.getenv("MAX_UPLOAD_MB", "16")) * 1024 * 1024
    ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "mp4"}
    IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
    UPLOAD_URL_TTL_SECONDS = int(os.getenv("UPLOAD_URL_TTL_SECONDS", "3600"))

    # Security
    SECRET_KEY = _secret_key()
    PASSWORD_HASH_METHOD = os.getenv("PASSWORD_HASH_METHOD", "scrypt")  # tests use a cheap pbkdf2
    JWT_ACCESS_MINUTES = int(os.getenv("JWT_ACCESS_MINUTES", "15"))
    JWT_REFRESH_DAYS = int(os.getenv("JWT_REFRESH_DAYS", "7"))
    CORS_ORIGINS = _list("CORS_ORIGINS", ["http://localhost:3000", "http://localhost:3001"])
    FLASK_DEBUG = _bool("FLASK_DEBUG", False)
    INTERNAL_EMIT_SECRET = os.getenv("INTERNAL_EMIT_SECRET")
    TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN")
    # Only disable for local testing without Twilio. Ignored in production.
    TWILIO_VALIDATE = _bool("TWILIO_VALIDATE", True) or ENV == "production"
    TRUST_PROXY = _bool("TRUST_PROXY", False)  # set when behind ngrok/Caddy
    IOT_DEVICE_KEY = os.getenv("IOT_DEVICE_KEY")  # shared key for the Raspberry Pi gateway
    DEVICE_SIGNATURE_MAX_SKEW_SECONDS = int(os.getenv("DEVICE_SIGNATURE_MAX_SKEW_SECONDS", "300"))

    # Rate limiting
    REDIS_URL = os.getenv("REDIS_URL")
    RATELIMIT_ENABLED = _bool("RATELIMIT_ENABLED", True)
    RATELIMIT_STORAGE_URI = os.getenv("RATELIMIT_STORAGE_URI") or REDIS_URL or "memory://"

    # Ingestion / dedup
    DEDUP_RADIUS_METERS = float(os.getenv("DEDUP_RADIUS_METERS", "500"))
    DEDUP_WINDOW_HOURS = float(os.getenv("DEDUP_WINDOW_HOURS", "24"))
    DEFAULT_CITY = os.getenv("DEFAULT_CITY", "Mumbai")
    GEOCODE_COUNTRY_CODES = os.getenv("GEOCODE_COUNTRY_CODES", "in")
    NOMINATIM_URL = os.getenv("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search")
    GEOCODER_USER_AGENT = os.getenv("GEOCODER_USER_AGENT", "ResQNet/1.0 (crisis-response research prototype)")

    # Trust policy
    TRUST_POLICY_NO_PHOTO_P0_DISPATCH = _bool("TRUST_POLICY_NO_PHOTO_P0_DISPATCH", True)
    TRUSTED_SOURCES = tuple(_list("TRUSTED_SOURCES", ["iot_sensor", "dispatcher"]))

    # AI verification
    GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    VERIFICATION_PRIMARY = os.getenv("VERIFICATION_PRIMARY", "gemini")  # gemini | matcher
    MATCHER_CKPT_PATH = os.getenv("MATCHER_CKPT_PATH")
    MATCHER_THRESHOLDS_PATH = os.getenv(
        "MATCHER_THRESHOLDS_PATH",
        os.path.join(BASE_DIR, "..", "ml", "matcher", "thresholds.json"),
    )
    JOB_WORKER_ENABLED = _bool("JOB_WORKER_ENABLED", True)
    JOB_POLL_SECONDS = float(os.getenv("JOB_POLL_SECONDS", "1.0"))
    JOB_MAX_ATTEMPTS = int(os.getenv("JOB_MAX_ATTEMPTS", "5"))

    # Real-time
    GPS_PERSIST_INTERVAL_SECONDS = float(os.getenv("GPS_PERSIST_INTERVAL_SECONDS", "30"))

    # Dispatch
    DISPATCH_BBOX = _floats("DISPATCH_BBOX", (18.8, 72.7, 19.3, 73.0))  # lat_min,lng_min,lat_max,lng_max
    DECLINE_COOLDOWN_MINUTES = float(os.getenv("DECLINE_COOLDOWN_MINUTES", "15"))
    PROXIMITY_ALERT_RADIUS_METERS = float(os.getenv("PROXIMITY_ALERT_RADIUS_METERS", "3000"))

    # Misc
    DANGER_ZONE_RADIUS_METERS = 500
    NEARBY_ALERT_RADIUS_METERS = 5000
    RESPONSE_TIME_THRESHOLD_MINUTES = 15
    CRITICAL_SEVERITY_LEVELS = ["critical", "high"]
    RETENTION_PHONE_DAYS = int(os.getenv("RETENTION_PHONE_DAYS", "30"))
    RETENTION_MEDIA_DAYS = int(os.getenv("RETENTION_MEDIA_DAYS", "90"))

    @staticmethod
    def init_app(app):
        os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)
