import threading

import pytest

from services import realtime
from services.ingest import IngestValidationError, ingest_report
from tests.conftest import MUMBAI, query, report

LAT, LNG = MUMBAI
DEG_PER_M = 1 / 111_195  # latitude degrees per metre


def _ingest(**kw):
    base = dict(source="web", type="fire", severity="medium", lat=LAT, lng=LNG)
    base.update(kw)
    return ingest_report(**base)


def test_merge_inside_500m_and_create_outside():
    a = _ingest()
    b = _ingest(lat=LAT + 490 * DEG_PER_M)
    c = _ingest(lat=LAT + 520 * DEG_PER_M)
    assert a.status == "created"
    assert b.status == "merged" and b.incident_id == a.incident_id and b.report_count == 2
    assert c.status == "created" and c.incident_id != a.incident_id


def test_type_mismatch_creates_new_incident():
    a = _ingest(type="fire")
    b = _ingest(type="medical")
    assert b.status == "created" and b.incident_id != a.incident_id


def test_type_aliases_normalised():
    assert _ingest(type="Medical Emergency").incident["type"] == "medical"
    assert _ingest(type="weird-thing", lat=LAT + 0.1).incident["type"] == "other"


def test_24h_window():
    a = _ingest()
    from database import db

    with db() as conn:
        conn.execute("UPDATE incidents SET created_at = strftime('%Y-%m-%dT%H:%M:%SZ','now','-25 hours') WHERE id = ?",
                     (a.incident_id,))
        conn.commit()
    assert _ingest().status == "created"


def test_closed_incident_is_not_merged_into():
    a = _ingest()
    from database import db

    with db() as conn:
        conn.execute("UPDATE incidents SET status = 'resolved' WHERE id = ?", (a.incident_id,))
        conn.commit()
    assert _ingest().status == "created"


def test_severity_escalates_but_never_downgrades():
    a = _ingest(severity="medium")
    b = _ingest(severity="critical")
    assert b.severity_upgraded
    c = _ingest(severity="low")
    assert not c.severity_upgraded
    assert query("SELECT severity FROM incidents WHERE id = ?", (a.incident_id,))[0]["severity"] == "critical"
    timeline = query("SELECT description FROM incident_timeline WHERE incident_id = ?", (a.incident_id,))
    assert any("upgraded MEDIUM -> CRITICAL" in t["description"] for t in timeline)


def test_merges_into_nearest_candidate():
    far = _ingest(lat=LAT + 400 * DEG_PER_M)
    near = _ingest(lat=LAT - 600 * DEG_PER_M)  # >500 m from `far`, so a separate incident
    r = _ingest(lat=LAT - 450 * DEG_PER_M)  # 50 m from `near`, 850 m from `far`
    assert r.incident_id == near.incident_id != far.incident_id


def test_external_id_is_idempotent():
    a = _ingest(source="sms", external_id="SM123")
    b = _ingest(source="sms", external_id="SM123", lat=LAT + 1)
    assert b.status == "duplicate" and b.incident_id == a.incident_id
    assert len(query("SELECT * FROM incidents")) == 1
    # same external id from another source is a different report
    assert _ingest(source="mesh", external_id="SM123").status == "merged"


def test_validation():
    with pytest.raises(IngestValidationError):
        _ingest(lat="abc")
    with pytest.raises(IngestValidationError):
        _ingest(lat=123)
    with pytest.raises(IngestValidationError):
        _ingest(severity="apocalyptic")
    assert _ingest(lat=str(LAT), lng=str(LNG)).status == "created"  # string coordinates accepted


def test_concurrent_double_submit_creates_one_incident():
    results, errors = [], []
    barrier = threading.Barrier(8)

    def worker(i):
        try:
            barrier.wait()
            results.append(_ingest(reporter_id=100 + i, lat=LAT + i * 5 * DEG_PER_M))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    incidents = query("SELECT * FROM incidents")
    assert len(incidents) == 1
    assert incidents[0]["report_count"] == 8
    assert sorted(r.status for r in results).count("created") == 1


def test_create_emits_incident_created_after_commit():
    realtime.clear_sent()
    r = _ingest()
    sent = realtime.sent_events("incident_created")
    assert any(e[1].get("id") == r.incident_id for e in sent)
    _ingest()
    assert realtime.sent_events("incident_merged")


def test_web_route_uses_ingest(client, headers):
    r = report(client, headers("citizen"), client_id="c-1")
    assert r.status_code == 201
    again = report(client, headers("citizen"), client_id="c-1")
    assert again.status_code == 200 and again.get_json()["status"] == "duplicate"
    assert report(client, headers("citizen"), lat="bad").status_code == 400
    ev = query("SELECT * FROM report_events")
    assert len(ev) == 1 and ev[0]["reporter_key"].startswith("user:")


def test_timestamps_are_utc_z(client, headers):
    iid = report(client, headers("citizen")).get_json()["incident_id"]
    row = query("SELECT created_at, updated_at FROM incidents WHERE id = ?", (iid,))[0]
    assert row["created_at"].endswith("Z") and "T" in row["created_at"]
