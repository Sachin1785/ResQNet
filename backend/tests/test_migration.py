"""A database created by the old init_db() is upgraded in place without data loss."""
import sqlite3

from werkzeug.security import check_password_hash

from database import current_version, init_db

LEGACY_DDL = [
    """CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
       name TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('user','responder')), email TEXT, phone TEXT, avatar TEXT,
       status TEXT DEFAULT 'active', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, last_login TIMESTAMP)""",
    """CREATE TABLE incidents (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, description TEXT, type TEXT NOT NULL,
       severity TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', lat REAL NOT NULL, lng REAL NOT NULL, location_name TEXT,
       report_source TEXT, reported_by INTEGER, reporter_phone TEXT, victims_count INTEGER DEFAULT 0, report_count INTEGER DEFAULT 1,
       sosmesh_messages TEXT, is_verified INTEGER DEFAULT 0, verification_score INTEGER DEFAULT 0, ai_analysis TEXT,
       system_id_source TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
       resolved_at TIMESTAMP)""",
    """CREATE TABLE personnel (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT NOT NULL, role TEXT NOT NULL,
       status TEXT NOT NULL DEFAULT 'available', lat REAL, lng REAL, assigned_incident_id INTEGER,
       created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
       FOREIGN KEY (assigned_incident_id) REFERENCES incidents(id))""",
    """CREATE TABLE incident_timeline (id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER NOT NULL, event_type TEXT NOT NULL,
       description TEXT NOT NULL, user_id INTEGER, user_name TEXT, metadata TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
       FOREIGN KEY (incident_id) REFERENCES incidents(id))""",
]


def test_legacy_database_is_upgraded(tmp_path):
    path = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(path)
    for ddl in LEGACY_DDL:
        conn.execute(ddl)
    conn.execute("INSERT INTO users (username, password, name, role) VALUES ('user1', 'password123', 'Ops', 'user')")
    conn.execute("INSERT INTO users (username, password, name, role) VALUES ('responder1', 'password123', 'John', 'responder')")
    conn.execute("""INSERT INTO incidents (title, type, severity, lat, lng, is_verified, created_at, updated_at)
                    VALUES ('Fire', 'fire', 'high', 19.0, 72.8, -1, '2026-12-01 10:00:00', '2026-12-01T15:30:00.123456')""")
    conn.execute("INSERT INTO personnel (user_id, name, role, status, assigned_incident_id) VALUES (2, 'John', 'Firefighter', 'en-route', 1)")
    conn.execute("INSERT INTO incident_timeline (incident_id, event_type, description) VALUES (1, 'incident_created', 'x')")
    conn.commit()
    conn.close()

    init_db(path)
    init_db(path)  # idempotent

    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    assert current_version(conn) == 2
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)")]
    assert "password" not in cols and "password_hash" in cols
    users = {r["username"]: dict(r) for r in conn.execute("SELECT * FROM users")}
    assert users["user1"]["role"] == "dispatcher"
    assert check_password_hash(users["user1"]["password_hash"], "password123")
    inc = dict(conn.execute("SELECT * FROM incidents").fetchone())
    assert inc["created_at"] == "2026-12-01T10:00:00Z"  # CURRENT_TIMESTAMP was already UTC
    assert inc["updated_at"].endswith("Z")
    assert (inc["trust_state"], inc["dispatchable"]) == ("suspected_fraud", 0)
    a = dict(conn.execute("SELECT * FROM assignments").fetchone())
    assert (a["incident_id"], a["personnel_id"], a["state"]) == (1, 1, "en_route")
    # FK text references still point at the real tables, not the temporary legacy ones
    ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'incident_timeline'").fetchone()[0]
    assert "REFERENCES incidents(id)" in ddl and "_legacy_" not in ddl
    assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE '_legacy_%'").fetchone()[0] == 0
    conn.close()
