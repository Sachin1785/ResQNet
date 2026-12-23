"""Image Recapture Detection (IRD) signals that run in the API process.

Cheap, model-free signals that are always on:
  * dHash near-duplicate lookup: the same photo already submitted for a *different*, distant
    incident is strong evidence of a recycled image.
  * EXIF summary: missing camera EXIF or an editing-software tag is weak evidence.

The learned moire/recapture detector lives in ml/ird and is loaded when IRD_CKPT_PATH is set.
"""
import logging
import os
import sys

from PIL import ExifTags, Image

log = logging.getLogger(__name__)
DUPLICATE_MAX_HAMMING = 6
DUPLICATE_MIN_DISTANCE_M = 2000
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_model = {"tried": False, "runtime": None, "reason": "IRD_CKPT_PATH not set"}


def dhash(path, size=8):
    with Image.open(path) as img:
        g = img.convert("L").resize((size + 1, size), Image.Resampling.LANCZOS)
        px = list(g.tobytes())  # 'L' mode: one byte per pixel
    bits = 0
    for row in range(size):
        for col in range(size):
            left = px[row * (size + 1) + col]
            right = px[row * (size + 1) + col + 1]
            bits = (bits << 1) | (1 if left > right else 0)
    return f"{bits:0{size * size // 4}x}"


def hamming(a, b):
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def exif_summary(path):
    try:
        with Image.open(path) as img:
            exif = img.getexif()
    except Exception:
        return {"has_exif": False}
    if not exif:
        return {"has_exif": False}
    named = {ExifTags.TAGS.get(k, str(k)): v for k, v in exif.items()}
    return {
        "has_exif": True,
        "make": str(named.get("Make", "")) or None,
        "model": str(named.get("Model", "")) or None,
        "software": str(named.get("Software", "")) or None,
        "datetime": str(named.get("DateTime", "")) or None,
    }


def find_recycled(conn, attachment_id, incident, phash):
    """Return a prior attachment on a distant, different incident with a near-identical hash."""
    from utils.geo_utils import calculate_distance

    rows = conn.execute(
        """SELECT a.id, a.incident_id, a.phash, i.lat, i.lng FROM attachments a
           JOIN incidents i ON i.id = a.incident_id
           WHERE a.id != ? AND a.incident_id != ? AND a.phash IS NOT NULL""",
        (attachment_id, incident["id"]),
    ).fetchall()
    for r in rows:
        if hamming(phash, r["phash"]) <= DUPLICATE_MAX_HAMMING:
            d = calculate_distance(incident["lat"], incident["lng"], r["lat"], r["lng"])
            if d >= DUPLICATE_MIN_DISTANCE_M:
                return {"attachment_id": r["id"], "incident_id": r["incident_id"], "distance_m": round(d)}
    return None


def recapture_score(path):
    """Probability the image is a photo of a screen, or None if the model is not available."""
    if not _model["tried"]:
        _model["tried"] = True
        ckpt = os.getenv("IRD_CKPT_PATH")
        if ckpt and os.path.exists(ckpt):
            try:
                if REPO_ROOT not in sys.path:
                    sys.path.insert(0, REPO_ROOT)
                from ml.ird.inference import IRDRuntime

                _model["runtime"] = IRDRuntime.load(ckpt)
                _model["reason"] = "loaded"
            except Exception as exc:
                _model["reason"] = f"load failed: {exc}"
        elif ckpt:
            _model["reason"] = f"checkpoint not found: {ckpt}"
    if _model["runtime"] is None:
        return None
    return float(_model["runtime"].score(path))


def status():
    return {"model_available": _model["runtime"] is not None, "reason": _model["reason"]}
