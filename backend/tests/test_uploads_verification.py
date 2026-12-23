"""Upload hardening, signed URLs, the verification job pipeline and the job queue."""
import io
import json

from PIL import Image

from services import jobs
from tests.conftest import jpeg_bytes, query, report

GEMINI_MATCH = {"success": True, "is_verified": 1, "confidence_score": 91, "analysis": "Flames visible",
                "severity_estimate": "critical", "model": "gemini-test", "latency_ms": 5, "raw": {}}
GEMINI_FAKE = {**GEMINI_MATCH, "is_verified": -1, "analysis": "Stock photo"}


def upload(client, hdrs, iid, data, name="a.jpg"):
    return client.post(f"/api/incidents/{iid}/upload", data={"file": (data, name)}, headers=hdrs,
                       content_type="multipart/form-data")


def test_rejects_disallowed_and_fake_images(client, headers):
    iid = report(client, headers("citizen")).get_json()["incident_id"]
    h = headers("citizen")
    assert upload(client, h, iid, io.BytesIO(b"<?php evil(); ?>"), "x.php").status_code == 400
    assert upload(client, h, iid, io.BytesIO(b"not really a jpeg"), "x.jpg").status_code == 400
    assert upload(client, h, iid, io.BytesIO(b"\x00" * 64), "x.mp4").status_code == 400
    assert query("SELECT * FROM attachments") == []


def test_exif_is_stripped_but_summary_kept_and_name_randomised(client, headers):
    exif = Image.Exif()
    exif[0x010F] = "TestCam"  # Make
    exif[0x0131] = "Photoshop"  # Software
    iid = report(client, headers("citizen")).get_json()["incident_id"]
    r = upload(client, headers("citizen"), iid, jpeg_bytes(exif=exif.tobytes()), "my holiday.jpg")
    assert r.status_code == 201
    att = query("SELECT * FROM attachments")[0]
    assert "holiday" not in att["filepath"] and len(att["sha256"]) == 64 and att["phash"]
    assert json.loads(att["exif_json"])["make"] == "TestCam"
    from utils.file_utils import abs_path

    with Image.open(abs_path(att["filepath"])) as img:
        assert not img.getexif()
    assert query("SELECT kind, state FROM jobs") == [{"kind": "verify_attachment", "state": "queued"}]


def test_signed_upload_urls(client, headers):
    iid = report(client, headers("citizen")).get_json()["incident_id"]
    url = upload(client, headers("citizen"), iid, jpeg_bytes()).get_json()["attachment"]["url"]
    assert client.get(url).status_code == 200
    assert client.get(url.split("?")[0]).status_code == 403
    assert client.get(url.split("?")[0] + "?sig=forged").status_code == 403


def test_verification_match_makes_incident_trusted(client, headers, monkeypatch):
    monkeypatch.setattr("utils.ai_utils.ai_handler.verify_incident_photo", lambda *a: GEMINI_MATCH)
    iid = report(client, headers("citizen"), severity="high").get_json()["incident_id"]
    upload(client, headers("citizen"), iid, jpeg_bytes())
    done = jobs.run_pending()
    assert [j["state"] for j in done] == ["done"]
    inc = query("SELECT * FROM incidents WHERE id = ?", (iid,))[0]
    assert (inc["trust_state"], inc["dispatchable"], inc["is_verified"]) == ("trusted", 1, 1)
    assert inc["ai_severity_suggestion"] == "critical" and inc["severity"] == "high"  # suggestion only
    v = query("SELECT * FROM verifications")
    assert len(v) == 1 and v[0]["model"] == "gemini" and v[0]["is_primary"] == 1


def test_verification_fraud_blocks_dispatch_and_queues_review(client, headers, monkeypatch):
    monkeypatch.setattr("utils.ai_utils.ai_handler.verify_incident_photo", lambda *a: GEMINI_FAKE)
    iid = report(client, headers("citizen"), severity="critical").get_json()["incident_id"]
    assert query("SELECT dispatchable FROM incidents")[0]["dispatchable"] == 1  # no-photo P0 policy
    upload(client, headers("citizen"), iid, jpeg_bytes())
    assert query("SELECT dispatchable FROM incidents")[0]["dispatchable"] == 0  # photo pending verification
    jobs.run_pending()
    inc = query("SELECT * FROM incidents")[0]
    assert inc["trust_state"] == "suspected_fraud" and inc["dispatchable"] == 0
    queue = client.get("/api/incidents/review-queue", headers=headers("user1")).get_json()["incidents"]
    assert queue[0]["id"] == iid


def test_transient_gemini_error_retries_then_records_error(client, headers, monkeypatch):
    calls = []

    def flaky(*a):
        calls.append(1)
        return {"success": False, "transient": True, "error": "503"}

    monkeypatch.setattr("utils.ai_utils.ai_handler.verify_incident_photo", flaky)
    monkeypatch.setattr(jobs, "BACKOFF_BASE_SECONDS", 0)
    iid = report(client, headers("citizen")).get_json()["incident_id"]
    upload(client, headers("citizen"), iid, jpeg_bytes())
    for _ in range(10):
        jobs.run_pending()
    job = query("SELECT * FROM jobs")[0]
    assert job["state"] == "done" and job["attempts"] == 5 and len(calls) == 5
    assert query("SELECT verdict FROM verifications")[0]["verdict"] == "error"
    assert query("SELECT trust_state FROM incidents")[0]["trust_state"] == "unverified"


def test_recycled_photo_on_distant_incident_is_fraud(client, headers, monkeypatch):
    monkeypatch.setattr("utils.ai_utils.ai_handler.verify_incident_photo", lambda *a: GEMINI_MATCH)

    def pattern(x, y):
        return ((x * 7) % 256, (y * 13) % 256, ((x + y) * 5) % 256)

    a = report(client, headers("citizen"), lat=19.07).get_json()["incident_id"]
    upload(client, headers("citizen"), a, jpeg_bytes(pattern=pattern))
    jobs.run_pending()
    b = report(client, headers("citizen2"), lat=18.95).get_json()["incident_id"]  # ~13 km away
    upload(client, headers("citizen2"), b, jpeg_bytes(pattern=pattern))
    jobs.run_pending()
    assert query("SELECT trust_state FROM incidents WHERE id = ?", (b,))[0]["trust_state"] == "suspected_fraud"
    rows = query("SELECT model, verdict, is_primary FROM verifications WHERE incident_id = ?", (b,))
    assert {"model": "ird-duplicate", "verdict": "fraud", "is_primary": 1} in rows


def test_job_without_handler_goes_dead_and_stale_jobs_recover():
    from database import db

    with db() as conn:
        jobs.enqueue(conn, "nonexistent", {})
        conn.execute("INSERT INTO jobs (kind, payload_json, state, locked_at) VALUES ('verify_attachment', '{\"attachment_id\": 999}', 'running', '2000-01-01T00:00:00Z')")
        conn.commit()
    assert jobs.recover_stale() == 1
    jobs.run_pending()
    states = {r["kind"]: r["state"] for r in query("SELECT kind, state FROM jobs")}
    assert states == {"nonexistent": "dead", "verify_attachment": "done"}
    assert jobs.stats()["counts"]["dead"] == 1


def test_ai_health_and_audit(client, headers, monkeypatch):
    body = client.get("/api/ai/health", headers=headers("user1")).get_json()
    assert body["matcher"]["available"] is False and "MATCHER_CKPT_PATH" in body["matcher"]["reason"]
    audit = client.get("/api/ai/audit", headers=headers("user1")).get_json()
    assert audit["compared"] == 0
