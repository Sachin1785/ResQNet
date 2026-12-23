"""DB-backed job queue (replaces the thread-per-upload verification).

* `enqueue(conn, kind, payload)` inside the caller's transaction, so a job exists iff the
  data it refers to was committed.
* `run_pending()` claims jobs atomically (UPDATE ... RETURNING), runs the handler, and on
  failure retries with exponential backoff up to max_attempts, then marks the job `dead`.
* Jobs left `running` by a crashed process are re-queued by `recover_stale()`.
"""
import json
import logging
import time

from config import Config
from database import db, get_db_connection
from utils.timeutil import utc_iso_in, utcnow_iso

log = logging.getLogger(__name__)

HANDLERS = {}
BACKOFF_BASE_SECONDS = 2.0
STALE_AFTER_SECONDS = 300


class RetryableJobError(Exception):
    """Raise from a handler to retry with backoff (e.g. an API timeout)."""


def handler(kind):
    def wrap(fn):
        HANDLERS[kind] = fn
        return fn

    return wrap


def enqueue(conn, kind, payload, max_attempts=None):
    cur = conn.execute(
        "INSERT INTO jobs (kind, payload_json, max_attempts, next_run_at) VALUES (?, ?, ?, ?)",
        (kind, json.dumps(payload), max_attempts or Config.JOB_MAX_ATTEMPTS, utcnow_iso()),
    )
    return cur.lastrowid


def _claim():
    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """UPDATE jobs SET state = 'running', attempts = attempts + 1, locked_at = ?, updated_at = ?
               WHERE id = (SELECT id FROM jobs WHERE state = 'queued' AND next_run_at <= ?
                           ORDER BY id LIMIT 1)
               RETURNING *""",
            (utcnow_iso(), utcnow_iso(), utcnow_iso()),
        ).fetchone()
        conn.commit()
        return dict(row) if row else None
    finally:
        conn.close()


def _finish(job_id, state, error=None, next_run_at=None):
    with db() as conn:
        conn.execute(
            """UPDATE jobs SET state = ?, last_error = ?, next_run_at = COALESCE(?, next_run_at),
                   locked_at = NULL, updated_at = ? WHERE id = ?""",
            (state, error, next_run_at, utcnow_iso(), job_id),
        )
        conn.commit()


def run_one():
    job = _claim()
    if not job:
        return None
    fn = HANDLERS.get(job["kind"])
    if fn is None:
        _finish(job["id"], "dead", f"no handler for {job['kind']}")
        return job
    try:
        # Handlers get the job too, so the last attempt can record a terminal result.
        fn(json.loads(job["payload_json"]), job)
        _finish(job["id"], "done")
        job["state"] = "done"
    except Exception as exc:  # noqa: BLE001 - every failure is recorded on the job
        retryable = isinstance(exc, RetryableJobError)
        if retryable and job["attempts"] < job["max_attempts"]:
            delay = BACKOFF_BASE_SECONDS * (2 ** (job["attempts"] - 1))
            _finish(job["id"], "queued", str(exc), utc_iso_in(delay))
            job["state"] = "queued"
        else:
            log.exception("job %s (%s) failed permanently", job["id"], job["kind"])
            _finish(job["id"], "dead", f"{type(exc).__name__}: {exc}")
            job["state"] = "dead"
    return job


def run_pending(limit=50):
    done = []
    for _ in range(limit):
        job = run_one()
        if job is None:
            break
        done.append(job)
    return done


def recover_stale():
    with db() as conn:
        n = conn.execute(
            """UPDATE jobs SET state = 'queued', locked_at = NULL
               WHERE state = 'running' AND julianday(locked_at) < julianday('now', ?)""",
            (f"-{STALE_AFTER_SECONDS} seconds",),
        ).rowcount
        conn.commit()
    if n:
        log.warning("re-queued %s stale jobs", n)
    return n


def stats():
    with db() as conn:
        rows = conn.execute("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state").fetchall()
        dead = [dict(r) for r in conn.execute(
            "SELECT id, kind, attempts, last_error, updated_at FROM jobs WHERE state = 'dead' ORDER BY id DESC LIMIT 20"
        )]
    return {"counts": {r["state"]: r["n"] for r in rows}, "dead": dead}


def worker_loop(sleep=time.sleep):
    """Background loop run inside the API process (as a socketio background task)."""
    recover_stale()
    while True:
        try:
            if not run_pending():
                sleep(Config.JOB_POLL_SECONDS)
        except Exception:  # keep the loop alive
            log.exception("job loop error")
            sleep(Config.JOB_POLL_SECONDS)
