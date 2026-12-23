"""Trust state for an incident, and whether the AI worker may auto-dispatch it.

`compute_trust` is a pure function so the policy is easy to test and to explain:

1. dispatcher override         -> dispatcher_confirmed (or suspected_fraud when rejected)
2. trusted source (IoT sensor, dispatcher-created) -> trusted
3. >= 2 independent reports (distinct reporter or source) -> trusted
4. forensic fraud (recycled photo / recapture detector) -> suspected_fraud
   (a recycled image outranks a content "match": the content can match because it is real,
   just from somewhere else)
5. any primary verification 'match' -> trusted
6. any primary verification 'fraud' or 'mismatch' -> suspected_fraud
7. verification ran but abstained / errored -> unverified
8. otherwise -> pending

Dispatchable: trusted or dispatcher_confirmed; plus, by policy, a *pending* critical incident
with no photo evidence at all (a P0 SOS must not wait for corroboration).
"""
import json

from config import Config
from domain.states import DISPATCHABLE_TRUST_STATES


def compute_trust(incident, verifications, reports, policy=None):
    policy = policy or {}
    no_photo_p0 = policy.get("no_photo_p0_dispatch", Config.TRUST_POLICY_NO_PHOTO_P0_DISPATCH)
    trusted_sources = policy.get("trusted_sources", Config.TRUSTED_SOURCES)

    override = incident.get("trust_override")
    if override == "confirmed":
        return "dispatcher_confirmed", True
    if override == "rejected":
        return "suspected_fraud", False

    primary = [v for v in verifications if v.get("is_primary")]
    verdicts = {v["verdict"] for v in primary}

    if incident.get("report_source") in trusted_sources:
        state = "trusted"
    elif _independent_reports(reports) >= 2:
        state = "trusted"
    elif any(v["verdict"] == "fraud" and str(v.get("model", "")).startswith("ird") for v in primary):
        state = "suspected_fraud"
    elif "match" in verdicts:
        state = "trusted"
    elif verdicts & {"fraud", "mismatch"}:
        state = "suspected_fraud"
    elif verdicts & {"abstain", "error"}:
        state = "unverified"
    else:
        state = "pending"

    dispatchable = state in DISPATCHABLE_TRUST_STATES
    if (
        not dispatchable
        and state == "pending"
        and no_photo_p0
        and incident.get("severity") == "critical"
        and not incident.get("has_photo")
    ):
        dispatchable = True
    return state, dispatchable


def _independent_reports(reports):
    keys = set()
    for r in reports:
        if r.get("status") not in ("created", "merged"):
            continue
        keys.add(r.get("reporter_key") or f"{r.get('source')}:{r.get('id')}")
    return len(keys)


def legacy_is_verified(state):
    return {"trusted": 1, "dispatcher_confirmed": 1, "suspected_fraud": -1}.get(state, 0)


def recompute(conn, incident_id):
    """Recompute and store trust for one incident inside the caller's transaction.

    Returns (old_state, new_state, dispatchable).
    """
    row = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if not row:
        return None, None, False
    incident = dict(row)
    incident["has_photo"] = (
        conn.execute(
            "SELECT 1 FROM attachments WHERE incident_id = ? AND file_type = 'image' LIMIT 1",
            (incident_id,),
        ).fetchone()
        is not None
    )
    verifications = [
        dict(r) for r in conn.execute("SELECT * FROM verifications WHERE incident_id = ?", (incident_id,))
    ]
    reports = [
        dict(r) for r in conn.execute("SELECT * FROM report_events WHERE incident_id = ?", (incident_id,))
    ]
    state, dispatchable = compute_trust(incident, verifications, reports)
    conn.execute(
        "UPDATE incidents SET trust_state = ?, dispatchable = ?, is_verified = ? WHERE id = ?",
        (state, int(dispatchable), legacy_is_verified(state), incident_id),
    )
    if state != incident["trust_state"]:
        conn.execute(
            """INSERT INTO incident_timeline (incident_id, event_type, description, user_name, metadata)
               VALUES (?, 'trust_changed', ?, 'Trust Engine', ?)""",
            (
                incident_id,
                f"Trust changed from {incident['trust_state']} to {state}"
                + (" (auto-dispatch allowed)" if dispatchable else ""),
                json.dumps({"from": incident["trust_state"], "to": state, "dispatchable": dispatchable}),
            ),
        )
    return incident["trust_state"], state, dispatchable
