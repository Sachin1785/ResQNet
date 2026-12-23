"""Data retention job (docs/PRIVACY.md). Run nightly, e.g. from cron or Task Scheduler:

    uv run --project backend python scripts/retention.py            # apply
    uv run --project backend python scripts/retention.py --dry-run  # report only

* reporter_phone is cleared RETENTION_PHONE_DAYS after an incident is resolved/cancelled
  (report_events.reporter_key keeps only a hash so corroboration history survives).
* photos/videos are deleted RETENTION_MEDIA_DAYS after resolution, unless the incident is
  flagged as evidence (trust_state = suspected_fraud, kept for investigation).
"""
import argparse
import hashlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))

from config import Config  # noqa: E402
from database import db  # noqa: E402
from utils.file_utils import abs_path, delete_file  # noqa: E402


def run(dry_run=False):
    stats = {"phones_cleared": 0, "reporter_keys_hashed": 0, "files_deleted": 0}
    with db() as conn:
        closed = "status IN ('resolved','cancelled') AND resolved_at IS NOT NULL AND julianday(resolved_at) < julianday('now', ?)"
        phone_window = f"-{Config.RETENTION_PHONE_DAYS} days"
        rows = conn.execute(f"SELECT id FROM incidents WHERE reporter_phone IS NOT NULL AND {closed}", (phone_window,)).fetchall()
        stats["phones_cleared"] = len(rows)
        ids = [r["id"] for r in rows]
        keys = conn.execute(
            f"SELECT id, reporter_key FROM report_events WHERE reporter_key LIKE 'phone:%' AND incident_id IN ({','.join('?' * len(ids)) or 'NULL'})",
            ids,
        ).fetchall()
        stats["reporter_keys_hashed"] = len(keys)
        media_window = f"-{Config.RETENTION_MEDIA_DAYS} days"
        files = conn.execute(
            """SELECT a.id, a.filepath FROM attachments a JOIN incidents i ON i.id = a.incident_id
               WHERE i.trust_state != 'suspected_fraud' AND a.filepath != 'uploads/deleted'
                 AND i.status IN ('resolved','cancelled') AND i.resolved_at IS NOT NULL
                 AND julianday(i.resolved_at) < julianday('now', ?)""",
            (media_window,),
        ).fetchall()
        stats["files_deleted"] = len(files)
        if not dry_run:
            conn.execute(f"UPDATE incidents SET reporter_phone = NULL WHERE id IN ({','.join('?' * len(ids)) or 'NULL'})", ids)
            for k in keys:
                digest = hashlib.sha256(k["reporter_key"].encode()).hexdigest()[:16]
                conn.execute("UPDATE report_events SET reporter_key = ? WHERE id = ?", (f"phone-sha:{digest}", k["id"]))
            for f in files:
                delete_file(abs_path(f["filepath"]))
                conn.execute("UPDATE attachments SET filepath = 'uploads/deleted', file_size = 0 WHERE id = ?", (f["id"],))
            conn.commit()
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    print(run(ap.parse_args().dry_run))
