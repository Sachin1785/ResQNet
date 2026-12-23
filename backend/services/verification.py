"""Photo verification job: IRD checks, matcher (shadow or primary), Gemini, then trust.

Fallback chain for the *primary* verdict:
    matcher (if VERIFICATION_PRIMARY=matcher and it is confident)
      -> Gemini (on matcher abstain / unavailable)
        -> human review (trust stays unverified)
Every model's result is stored in `verifications` (one row per attachment per model), so
shadow mode can compare them later. A recycled photo (near-identical image already filed
for a distant incident) is recorded as a primary 'fraud' verdict.
"""
import json
import logging
import os
import time

from ai import ird
from ai import matcher as matcher_rt
from ai.claims import build_claims
from config import Config
from database import db, write_txn
from services import jobs, realtime, trust
from utils.ai_utils import ai_handler
from utils.file_utils import abs_path

log = logging.getLogger(__name__)
IRD_FRAUD_THRESHOLD = float(os.getenv("IRD_FRAUD_THRESHOLD", "0.9"))
GEMINI_VERDICT = {1: "match", 0: "abstain", -1: "fraud"}


def _load(attachment_id):
    with db() as conn:
        att = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        if not att:
            return None, None
        inc = conn.execute("SELECT * FROM incidents WHERE id = ?", (att["incident_id"],)).fetchone()
        return dict(att), dict(inc) if inc else None


def _row(model, verdict, *, score=None, ird_score=None, version=None, threshold_version=None,
         severity=None, raw=None, latency_ms=None, primary=False):
    return {
        "model": model,
        "model_version": version,
        "threshold_version": threshold_version,
        "verdict": verdict,
        "score": score,
        "ird_score": ird_score,
        "is_primary": 1 if primary else 0,
        "severity_estimate": severity,
        "raw_json": json.dumps(raw, default=str) if raw is not None else None,
        "latency_ms": latency_ms,
    }


@jobs.handler("verify_attachment")
def verify_attachment(payload, job=None):
    attachment, incident = _load(payload["attachment_id"])
    if not attachment or not incident:
        return
    path = abs_path(attachment["filepath"])
    last_attempt = job is None or job["attempts"] >= job["max_attempts"]
    rows = []

    # 1. IRD: recycled-image lookup and optional recapture model
    recycled = None
    if attachment.get("phash"):
        with db() as conn:
            recycled = ird.find_recycled(conn, attachment["id"], incident, attachment["phash"])
    rscore = None
    try:
        rscore = ird.recapture_score(path)
    except Exception as exc:
        log.warning("ird model failed: %s", exc)
    exif = json.loads(attachment["exif_json"]) if attachment.get("exif_json") else {}
    if recycled:
        rows.append(_row("ird-duplicate", "fraud", score=1.0, raw={"recycled_from": recycled}, primary=True))
    elif rscore is not None:
        rows.append(_row("ird-moire", "fraud" if rscore >= IRD_FRAUD_THRESHOLD else "abstain",
                         ird_score=rscore, raw={"exif": exif}, primary=rscore >= IRD_FRAUD_THRESHOLD))

    # 2. matcher
    matcher_row = None
    if matcher_rt.get() is not None:
        th = matcher_rt.thresholds()
        started = time.monotonic()
        try:
            p, per_claim = matcher_rt.score(path, build_claims(incident["type"], incident["description"]))
            verdict = matcher_rt.decide(p, th)
            matcher_row = _row("resqnet-matcher", verdict, score=p, version=matcher_rt.status()["model_version"],
                               threshold_version=th["version"], raw={"per_claim": per_claim},
                               latency_ms=int((time.monotonic() - started) * 1000))
        except Exception as exc:
            matcher_row = _row("resqnet-matcher", "error", raw={"error": str(exc)})
        rows.append(matcher_row)

    matcher_decides = (
        Config.VERIFICATION_PRIMARY == "matcher"
        and matcher_row is not None
        and matcher_row["verdict"] in ("match", "mismatch")
    )

    # 3. Gemini: always in shadow mode, primary unless the matcher decided
    g = ai_handler.verify_incident_photo(path, incident["type"], incident["description"] or "")
    if not g.get("success") and g.get("transient") and not last_attempt:
        raise jobs.RetryableJobError(g.get("error", "gemini transient error"))
    if g.get("success"):
        gemini_row = _row("gemini", GEMINI_VERDICT.get(g["is_verified"], "abstain"),
                          score=float(g.get("confidence_score") or 0) / 100.0,
                          version=g.get("model"), severity=g.get("severity_estimate"),
                          raw=g.get("raw"), latency_ms=g.get("latency_ms"))
    else:
        gemini_row = _row("gemini", "error", raw={"error": g.get("error")})
    if not matcher_decides:
        gemini_row["is_primary"] = 1
    elif matcher_row:
        matcher_row["is_primary"] = 1
    rows.append(gemini_row)

    primary = next((r for r in rows if r["is_primary"] and r["model"] in ("gemini", "resqnet-matcher")), None)
    with write_txn() as conn:
        for r in rows:
            conn.execute(
                """INSERT INTO verifications (attachment_id, incident_id, model, model_version, threshold_version,
                       verdict, score, ird_score, is_primary, severity_estimate, raw_json, latency_ms)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (attachment["id"], incident["id"], r["model"], r["model_version"], r["threshold_version"],
                 r["verdict"], r["score"], r["ird_score"], r["is_primary"], r["severity_estimate"],
                 r["raw_json"], r["latency_ms"]),
            )
        if primary:
            analysis = g.get("analysis") if primary["model"] == "gemini" else f"Matcher p={primary['score']:.2f}"
            conn.execute(
                """UPDATE incidents SET verification_score = ?, ai_analysis = ?,
                       ai_severity_suggestion = COALESCE(?, ai_severity_suggestion) WHERE id = ?""",
                (int(round((primary["score"] or 0) * 100)), analysis,
                 gemini_row["severity_estimate"] if gemini_row["severity_estimate"] in
                 ("low", "medium", "high", "critical") else None, incident["id"]),
            )
        summary = ", ".join(f"{r['model']}={r['verdict']}{'*' if r['is_primary'] else ''}" for r in rows)
        conn.execute(
            """INSERT INTO incident_timeline (incident_id, event_type, description, user_name, metadata)
               VALUES (?, 'ai_verification', ?, 'Verification Pipeline', ?)""",
            (incident["id"], f"Photo #{attachment['id']} checked: {summary}",
             json.dumps({"attachment_id": attachment["id"], "rows": [{k: r[k] for k in ("model", "verdict", "score", "is_primary")} for r in rows]})),
        )
        old, new, dispatchable = trust.recompute(conn, incident["id"])
    realtime.emit("incident_updated", {
        "incident_id": incident["id"], "type": "verification", "trust_state": new,
        "dispatchable": dispatchable, "summary": summary,
    }, audience="ops")
    if new == "suspected_fraud" and old != new:
        realtime.emit("review_required", {"incident_id": incident["id"], "trust_state": new}, audience="staff")
