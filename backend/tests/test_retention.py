import importlib.util
import os

from database import db
from services import jobs  # noqa: F401
from tests.conftest import jpeg_bytes, query, report

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "retention.py")


def load():
    spec = importlib.util.spec_from_file_location("retention", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_retention_clears_phone_and_old_media_but_keeps_fraud_evidence(client, headers):
    from services.ingest import ingest_report

    sms = ingest_report(source="sms", type="fire", severity="high", lat=19.0, lng=72.8, reporter_phone="+919800000009")
    keep = report(client, headers("citizen"), type="medical", lat=19.2).get_json()["incident_id"]
    old = report(client, headers("citizen2"), type="accident", lat=19.3).get_json()["incident_id"]
    for iid in (keep, old):
        client.post(f"/api/incidents/{iid}/upload", data={"file": (jpeg_bytes(), "a.jpg")},
                    headers=headers("citizen" if iid == keep else "citizen2"), content_type="multipart/form-data")
    with db() as conn:
        conn.execute("UPDATE incidents SET status = 'resolved', resolved_at = '2020-01-01T00:00:00Z'")
        conn.execute("UPDATE incidents SET trust_state = 'suspected_fraud' WHERE id = ?", (keep,))
        conn.commit()
    mod = load()
    assert mod.run(dry_run=True)["phones_cleared"] == 1
    stats = mod.run()
    assert stats == {"phones_cleared": 1, "reporter_keys_hashed": 1, "files_deleted": 1}
    assert query("SELECT reporter_phone FROM incidents WHERE id = ?", (sms.incident_id,))[0]["reporter_phone"] is None
    assert query("SELECT reporter_key FROM report_events WHERE incident_id = ?", (sms.incident_id,))[0]["reporter_key"].startswith("phone-sha:")
    paths = {r["incident_id"]: r["filepath"] for r in query("SELECT incident_id, filepath FROM attachments")}
    assert paths[old] == "uploads/deleted" and paths[keep] != "uploads/deleted"
    assert mod.run()["files_deleted"] == 0  # idempotent
