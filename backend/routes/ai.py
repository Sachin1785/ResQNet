"""AI status and shadow-mode audit endpoints (dispatch only)."""
from flask import Blueprint, jsonify

from ai import ird
from ai import matcher as matcher_rt
from auth.decorators import STAFF, require_auth
from config import Config
from database import db
from services import jobs
from utils.ai_utils import ai_handler

ai_bp = Blueprint("ai", __name__)


@ai_bp.route("/ai/health", methods=["GET"])
@require_auth(STAFF)
def ai_health():
    return jsonify(
        success=True,
        gemini={"configured": ai_handler.configured, "model": Config.GEMINI_MODEL},
        matcher=matcher_rt.status(),
        ird=ird.status(),
        jobs=jobs.stats(),
    )


@ai_bp.route("/ai/version", methods=["GET"])
@require_auth(STAFF)
def ai_version():
    st = matcher_rt.status()
    return jsonify(success=True, primary=Config.VERIFICATION_PRIMARY, gemini_model=Config.GEMINI_MODEL,
                   matcher_version=st["model_version"], threshold_version=st["threshold_version"])


@ai_bp.route("/ai/audit", methods=["GET"])
@require_auth(STAFF)
def ai_audit():
    """Matcher vs Gemini agreement per attachment, and dispatcher overrides as ground truth."""
    with db() as conn:
        rows = conn.execute(
            """SELECT g.attachment_id, g.incident_id, g.verdict AS gemini, m.verdict AS matcher,
                      m.score AS matcher_score, i.trust_override
               FROM verifications g
               JOIN verifications m ON m.attachment_id = g.attachment_id AND m.model = 'resqnet-matcher'
               JOIN incidents i ON i.id = g.incident_id
               WHERE g.model = 'gemini' AND g.verdict != 'error' AND m.verdict != 'error'"""
        ).fetchall()
        overrides = conn.execute(
            "SELECT trust_override, COUNT(*) AS n FROM incidents WHERE trust_override IS NOT NULL GROUP BY trust_override"
        ).fetchall()
        latency = conn.execute(
            "SELECT model, AVG(latency_ms) AS avg_ms, COUNT(*) AS n FROM verifications WHERE latency_ms IS NOT NULL GROUP BY model"
        ).fetchall()
    pairs = [dict(r) for r in rows]

    def norm(v):
        return {"fraud": "mismatch"}.get(v, v)

    decided = [p for p in pairs if norm(p["gemini"]) in ("match", "mismatch") and p["matcher"] in ("match", "mismatch")]
    agree = sum(1 for p in decided if norm(p["gemini"]) == p["matcher"])

    def precision(model):
        """Precision of 'match' against dispatcher decisions (confirmed = true, rejected = false)."""
        labelled = [p for p in pairs if p["trust_override"] in ("confirmed", "rejected") and norm(p[model]) == "match"]
        if not labelled:
            return None
        return round(sum(1 for p in labelled if p["trust_override"] == "confirmed") / len(labelled), 3)

    return jsonify(
        success=True,
        compared=len(pairs),
        both_decided=len(decided),
        agreement_rate=round(agree / len(decided), 3) if decided else None,
        disagreements=[p for p in decided if norm(p["gemini"]) != p["matcher"]][:100],
        match_precision={"gemini": precision("gemini"), "matcher": precision("matcher")},
        dispatcher_overrides={r["trust_override"]: r["n"] for r in overrides},
        latency_ms={r["model"]: {"avg": round(r["avg_ms"] or 0), "n": r["n"]} for r in latency},
    )
