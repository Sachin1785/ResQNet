"""Response shaping: PII stripping by role, phone masking, signed upload URLs."""
import re

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from config import Config

PII_FIELDS = ("reporter_phone", "reported_by")


def mask_phone(phone):
    if not phone:
        return phone
    digits = re.sub(r"\D", "", str(phone))
    if len(digits) <= 4:
        return "****"
    prefix = "+" if str(phone).strip().startswith("+") else ""
    return f"{prefix}{digits[:2]}{'*' * (len(digits) - 6)}{digits[-4:]}"


def _serializer():
    return URLSafeTimedSerializer(Config.SECRET_KEY, salt="upload-url")


def signed_upload_url(filepath):
    """filepath is the stored relative path, e.g. 'uploads/incident_3/abc.jpg'."""
    rel = filepath.split("uploads/", 1)[-1]
    sig = _serializer().dumps(rel)
    return f"/uploads/{rel}?sig={sig}"


def check_upload_signature(rel, sig):
    try:
        signed_rel = _serializer().loads(sig, max_age=Config.UPLOAD_URL_TTL_SECONDS)
    except (BadSignature, SignatureExpired):
        return False
    return signed_rel == rel


def attachment(row):
    data = dict(row)
    data.pop("exif_json", None)
    data["url"] = signed_upload_url(data["filepath"])
    return data


def incident(row, claims=None):
    data = dict(row)
    data["location"] = {"lat": data.get("lat"), "lng": data.get("lng")}
    staff = bool(claims) and claims.get("role") in ("dispatcher", "admin")
    own = bool(claims) and data.get("reported_by") == claims.get("user_id")
    if not staff:
        if own:
            data["reporter_phone"] = mask_phone(data.get("reporter_phone"))
        else:
            for f in PII_FIELDS:
                data.pop(f, None)
        data.pop("sosmesh_messages", None)
    return data
