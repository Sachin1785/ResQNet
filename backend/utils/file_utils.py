"""Upload handling: type allow-list, content check, UUID names, EXIF stripped on save.

The original EXIF summary is returned so it can be stored in attachments.exif_json (it is a
forensic signal), but the file served back never carries GPS or device metadata.
"""
import hashlib
import json
import os
import uuid

from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.utils import secure_filename

from ai.ird import dhash, exif_summary
from config import Config

MP4_BRANDS = (b"ftyp",)


class UploadRejected(ValueError):
    pass


def _ext(filename):
    return filename.rsplit(".", 1)[1].lower() if "." in filename else ""


def allowed_file(filename):
    return _ext(filename) in Config.ALLOWED_EXTENSIONS


def save_file(file, incident_id):
    if not file or not file.filename:
        raise UploadRejected("no file")
    ext = _ext(file.filename)
    if ext not in Config.ALLOWED_EXTENSIONS:
        raise UploadRejected(f"file type .{ext} not allowed")
    folder = os.path.join(Config.UPLOAD_FOLDER, f"incident_{int(incident_id)}")
    os.makedirs(folder, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}.{'jpg' if ext == 'jpeg' else ext}"
    path = os.path.join(folder, stored_name)
    raw = file.read()
    info = {"exif": None, "phash": None}

    if ext in Config.IMAGE_EXTENSIONS:
        tmp = path + ".upload"
        with open(tmp, "wb") as f:
            f.write(raw)
        try:
            with Image.open(tmp) as probe:
                probe.verify()  # structural check; rejects non-images with an image extension
            info["exif"] = exif_summary(tmp)
            with Image.open(tmp) as img:
                img.load()
                fmt = img.format
                clean = ImageOps.exif_transpose(img).copy()  # keep orientation, then drop metadata
                clean.info = {}  # no EXIF/GPS/ICC text chunks are written without an explicit kwarg
                if fmt == "JPEG" or ext in ("jpg", "jpeg"):
                    clean.convert("RGB").save(path, "JPEG", quality=92)
                elif fmt == "WEBP" or ext == "webp":
                    clean.save(path, "WEBP", quality=92)
                else:
                    clean.save(path, "PNG")
        except (UnidentifiedImageError, OSError, SyntaxError) as exc:
            raise UploadRejected("file is not a valid image") from exc
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        info["phash"] = dhash(path)
        file_type = "image"
    else:  # mp4
        if raw[4:8] not in MP4_BRANDS:
            raise UploadRejected("file is not a valid MP4")
        with open(path, "wb") as f:
            f.write(raw)
        file_type = "video"

    with open(path, "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest()
    return {
        "filename": secure_filename(file.filename) or stored_name,
        "filepath": f"uploads/incident_{int(incident_id)}/{stored_name}",
        "file_type": file_type,
        "file_size": os.path.getsize(path),
        "sha256": sha,
        "phash": info["phash"],
        "exif_json": json.dumps(info["exif"]) if info["exif"] is not None else None,
    }


def abs_path(filepath):
    """Absolute path of a stored relative path like 'uploads/incident_3/x.jpg'."""
    rel = filepath.split("uploads/", 1)[-1]
    return os.path.join(Config.UPLOAD_FOLDER, rel)


def delete_file(filepath):
    try:
        if os.path.exists(filepath):
            os.remove(filepath)
            return True
    except OSError:
        pass
    return False
