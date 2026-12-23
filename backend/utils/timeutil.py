"""UTC timestamp helpers. Every timestamp the backend writes is ISO-8601 UTC with a trailing Z."""
from datetime import datetime, timedelta, timezone

FMT = "%Y-%m-%dT%H:%M:%SZ"
SQL_NOW = "strftime('%Y-%m-%dT%H:%M:%SZ','now')"


def utcnow():
    return datetime.now(timezone.utc)


def utcnow_iso():
    return utcnow().strftime(FMT)


def iso(dt):
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime(FMT)


def utc_iso_in(seconds=0.0):
    return iso(utcnow() + timedelta(seconds=seconds))


def parse(value):
    """Parse any timestamp format the legacy DB may contain. Naive values are treated as UTC."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip().replace(" ", "T")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def normalize_legacy(value, naive_is_local):
    """Convert a legacy timestamp to ISO UTC Z.

    Legacy rows mixed two formats: SQLite CURRENT_TIMESTAMP ('YYYY-MM-DD HH:MM:SS', UTC)
    and Python datetime.now().isoformat() ('YYYY-MM-DDTHH:MM:SS.ffffff', server local time).
    """
    if value is None or value == "":
        return value
    text = str(value).strip()
    try:
        if text.endswith("Z") or "+" in text[10:]:
            return iso(parse(text))
        if "T" in text and naive_is_local:
            local = datetime.fromisoformat(text)
            return iso(local.astimezone())  # naive -> assumes server local zone
        return iso(parse(text))
    except ValueError:
        return value
