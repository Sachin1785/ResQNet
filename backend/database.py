"""SQLite access, schema and versioned migrations.

* Fresh databases get the latest schema directly.
* A legacy (pre-migration) database is detected by `users.password` and upgraded in place:
  passwords are hashed, role `user` becomes `dispatcher`, timestamps are normalised to UTC Z,
  and the new tables (report_events, verifications, assignments, jobs, ...) are created.

Every connection is short-lived. Use `db()` so connections are always closed.
"""
import logging
import os
import secrets
import sqlite3
from contextlib import contextmanager

from werkzeug.security import generate_password_hash

from config import Config
from utils.timeutil import normalize_legacy, utcnow_iso

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2
TS = "TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))"


def get_db_connection(path=None):
    conn = sqlite3.connect(path or Config.DATABASE_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def db():
    """Connection that is always closed. Commit explicitly; uncommitted work is rolled back."""
    conn = get_db_connection()
    try:
        yield conn
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()


@contextmanager
def write_txn():
    """BEGIN IMMEDIATE transaction: takes the write lock up front so check-then-write is atomic."""
    conn = get_db_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# --------------------------------------------------------------------------- schema

TABLES = {
    "users": f"""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            name TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('citizen','responder','dispatcher','admin')),
            email TEXT,
            phone TEXT,
            avatar TEXT,
            status TEXT DEFAULT 'active',
            created_at {TS},
            last_login TEXT
        )""",
    "incidents": f"""
        CREATE TABLE incidents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT,
            type TEXT NOT NULL,
            severity TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            location_name TEXT,
            location_confidence TEXT DEFAULT 'exact',
            report_source TEXT,
            reported_by INTEGER,
            reporter_phone TEXT,
            victims_count INTEGER DEFAULT 0,
            report_count INTEGER DEFAULT 1,
            sosmesh_messages TEXT,
            trust_state TEXT NOT NULL DEFAULT 'pending',
            trust_override TEXT,
            dispatchable INTEGER NOT NULL DEFAULT 0,
            is_verified INTEGER DEFAULT 0,
            verification_score INTEGER DEFAULT 0,
            ai_analysis TEXT,
            ai_severity_suggestion TEXT,
            system_id_source TEXT,
            created_at {TS},
            updated_at {TS},
            resolved_at TEXT
        )""",
    "personnel": f"""
        CREATE TABLE personnel (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            name TEXT NOT NULL,
            role TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            lat REAL,
            lng REAL,
            assigned_incident_id INTEGER,
            created_at {TS},
            updated_at {TS},
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (assigned_incident_id) REFERENCES incidents(id)
        )""",
    "resources": f"""
        CREATE TABLE resources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'available',
            lat REAL DEFAULT 0,
            lng REAL DEFAULT 0,
            is_public BOOLEAN DEFAULT 0,
            assigned_incident_id INTEGER,
            created_at {TS},
            updated_at {TS},
            FOREIGN KEY (assigned_incident_id) REFERENCES incidents(id)
        )""",
    "communications": f"""
        CREATE TABLE communications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id INTEGER,
            sender_id INTEGER,
            sender_name TEXT,
            message TEXT NOT NULL,
            type TEXT DEFAULT 'text',
            read_status BOOLEAN DEFAULT 0,
            created_at {TS},
            FOREIGN KEY (incident_id) REFERENCES incidents(id),
            FOREIGN KEY (sender_id) REFERENCES users(id)
        )""",
    "alerts": f"""
        CREATE TABLE alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id INTEGER,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            radius REAL NOT NULL,
            message TEXT NOT NULL,
            severity TEXT NOT NULL,
            created_at {TS},
            expires_at TEXT,
            FOREIGN KEY (incident_id) REFERENCES incidents(id)
        )""",
    "incident_timeline": f"""
        CREATE TABLE incident_timeline (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            description TEXT NOT NULL,
            user_id INTEGER,
            user_name TEXT,
            metadata TEXT,
            created_at {TS},
            FOREIGN KEY (incident_id) REFERENCES incidents(id)
        )""",
    "attachments": f"""
        CREATE TABLE attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            filepath TEXT NOT NULL,
            file_type TEXT NOT NULL,
            file_size INTEGER,
            uploaded_by INTEGER,
            sha256 TEXT,
            phash TEXT,
            exif_json TEXT,
            created_at {TS},
            FOREIGN KEY (incident_id) REFERENCES incidents(id)
        )""",
    "geofence_zones": f"""
        CREATE TABLE geofence_zones (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id INTEGER,
            name TEXT NOT NULL,
            lat REAL NOT NULL,
            lng REAL NOT NULL,
            radius REAL NOT NULL,
            zone_type TEXT NOT NULL,
            active BOOLEAN DEFAULT 1,
            created_by INTEGER,
            created_at {TS},
            FOREIGN KEY (incident_id) REFERENCES incidents(id)
        )""",
    "notifications": f"""
        CREATE TABLE notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            incident_id INTEGER,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            type TEXT NOT NULL,
            priority TEXT NOT NULL,
            read_status BOOLEAN DEFAULT 0,
            created_at {TS},
            FOREIGN KEY (incident_id) REFERENCES incidents(id)
        )""",
    # ---- new in schema v2 -------------------------------------------------
    "report_events": f"""
        CREATE TABLE report_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            external_id TEXT,
            incident_id INTEGER,
            status TEXT NOT NULL,
            reporter_key TEXT,
            payload_json TEXT,
            received_at {TS},
            UNIQUE (source, external_id),
            FOREIGN KEY (incident_id) REFERENCES incidents(id)
        )""",
    "verifications": f"""
        CREATE TABLE verifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attachment_id INTEGER,
            incident_id INTEGER NOT NULL,
            model TEXT NOT NULL,
            model_version TEXT,
            threshold_version TEXT,
            verdict TEXT NOT NULL CHECK(verdict IN ('match','mismatch','abstain','fraud','error')),
            score REAL,
            ird_score REAL,
            is_primary INTEGER NOT NULL DEFAULT 0,
            severity_estimate TEXT,
            raw_json TEXT,
            latency_ms INTEGER,
            created_at {TS},
            FOREIGN KEY (incident_id) REFERENCES incidents(id),
            FOREIGN KEY (attachment_id) REFERENCES attachments(id)
        )""",
    "assignments": f"""
        CREATE TABLE assignments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            incident_id INTEGER NOT NULL,
            personnel_id INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('dispatched','accepted','en_route','on_scene','completed','declined','cancelled')),
            assigned_by TEXT NOT NULL DEFAULT 'dispatcher',
            decision_layer TEXT,
            dispatched_at {TS},
            accepted_at TEXT,
            en_route_at TEXT,
            on_scene_at TEXT,
            completed_at TEXT,
            declined_at TEXT,
            cancelled_at TEXT,
            decline_reason TEXT,
            FOREIGN KEY (incident_id) REFERENCES incidents(id),
            FOREIGN KEY (personnel_id) REFERENCES personnel(id)
        )""",
    "jobs": f"""
        CREATE TABLE jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'queued' CHECK(state IN ('queued','running','done','dead')),
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 5,
            next_run_at {TS},
            locked_at TEXT,
            last_error TEXT,
            created_at {TS},
            updated_at {TS}
        )""",
    "devices": f"""
        CREATE TABLE devices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT UNIQUE NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('mesh_gateway','iot_node')),
            secret TEXT NOT NULL,
            name TEXT,
            registered_by INTEGER,
            active INTEGER NOT NULL DEFAULT 1,
            created_at {TS}
        )""",
    "mesh_bundles": f"""
        CREATE TABLE mesh_bundles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            msg_id TEXT UNIQUE NOT NULL,
            bundle_hash TEXT,
            origin_device_id TEXT,
            gateway_device_id TEXT,
            priority TEXT,
            hop_count INTEGER,
            payload_json TEXT,
            ack_status TEXT,
            incident_id INTEGER,
            received_at {TS},
            FOREIGN KEY (incident_id) REFERENCES incidents(id)
        )""",
    "revoked_tokens": """
        CREATE TABLE revoked_tokens (
            jti TEXT PRIMARY KEY,
            expires_at TEXT NOT NULL
        )""",
}

INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_incidents_status_type_created ON incidents(status, type, created_at)",
    "CREATE INDEX IF NOT EXISTS ix_incidents_lat_lng ON incidents(lat, lng)",
    "CREATE INDEX IF NOT EXISTS ix_personnel_assigned ON personnel(assigned_incident_id)",
    "CREATE INDEX IF NOT EXISTS ix_personnel_user ON personnel(user_id)",
    "CREATE INDEX IF NOT EXISTS ix_resources_assigned ON resources(assigned_incident_id)",
    "CREATE INDEX IF NOT EXISTS ix_timeline_incident_created ON incident_timeline(incident_id, created_at)",
    "CREATE INDEX IF NOT EXISTS ix_attachments_incident ON attachments(incident_id)",
    "CREATE INDEX IF NOT EXISTS ix_report_events_incident ON report_events(incident_id)",
    "CREATE INDEX IF NOT EXISTS ix_verifications_incident ON verifications(incident_id)",
    "CREATE INDEX IF NOT EXISTS ix_assignments_incident ON assignments(incident_id, state)",
    "CREATE INDEX IF NOT EXISTS ix_assignments_personnel ON assignments(personnel_id, state)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_state_next ON jobs(state, next_run_at)",
    "CREATE INDEX IF NOT EXISTS ix_comms_incident ON communications(incident_id, created_at)",
    "CREATE INDEX IF NOT EXISTS ix_attachments_phash ON attachments(phash)",
]

# Columns holding timestamps in legacy tables, used by the v1 -> v2 migration.
TIMESTAMP_COLUMNS = {
    "users": ["created_at", "last_login"],
    "incidents": ["created_at", "updated_at", "resolved_at"],
    "personnel": ["created_at", "updated_at"],
    "resources": ["created_at", "updated_at"],
    "communications": ["created_at"],
    "alerts": ["created_at", "expires_at"],
    "incident_timeline": ["created_at"],
    "attachments": ["created_at"],
    "geofence_zones": ["created_at"],
    "notifications": ["created_at"],
}


def _columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _table_exists(conn, table):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def current_version(conn):
    if not _table_exists(conn, "schema_migrations"):
        if _table_exists(conn, "users"):
            return 1  # legacy database created by the old init_db()
        return 0
    row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
    return row[0] or 0


def _record_version(conn, version):
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)"
    )
    conn.execute(
        "INSERT OR REPLACE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
        (version, utcnow_iso()),
    )


def _create_latest(conn):
    for ddl in TABLES.values():
        conn.execute(ddl)
    for ddl in INDEXES:
        conn.execute(ddl)
    _record_version(conn, SCHEMA_VERSION)


def _migrate_v1_to_v2(conn):
    """Rebuild every legacy table with the v2 DDL, converting data on the way."""
    conn.execute("PRAGMA legacy_alter_table=ON")  # keep FK text references pointing at final names
    for table, ddl in TABLES.items():
        if not _table_exists(conn, table):
            conn.execute(ddl)
            continue
        legacy = f"_legacy_{table}"
        conn.execute(f"ALTER TABLE {table} RENAME TO {legacy}")
        conn.execute(ddl)
        old_cols = _columns(conn, legacy)
        new_cols = _columns(conn, table)
        rows = conn.execute(f"SELECT * FROM {legacy}").fetchall()
        for row in rows:
            data = {c: row[c] for c in old_cols if c in new_cols}
            for col in TIMESTAMP_COLUMNS.get(table, []):
                if col in data:
                    data[col] = normalize_legacy(data[col], naive_is_local=True)
            if table == "users":
                data["password_hash"] = generate_password_hash(row["password"], method=Config.PASSWORD_HASH_METHOD)
                data["role"] = "dispatcher" if row["role"] == "user" else row["role"]
            if table == "incidents":
                verified = row["is_verified"] if "is_verified" in old_cols else 0
                data["trust_state"] = {1: "trusted", -1: "suspected_fraud"}.get(verified, "pending")
                data["dispatchable"] = 1 if verified == 1 else 0
            cols = ", ".join(data)
            marks = ", ".join("?" for _ in data)
            conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(data.values()))
        conn.execute(f"DROP TABLE {legacy}")
    # Legacy assignments live only on personnel.assigned_incident_id. Backfill rows so the
    # lifecycle and the dispatch worker see them.
    for p in conn.execute(
        "SELECT id, assigned_incident_id, status FROM personnel WHERE assigned_incident_id IS NOT NULL"
    ).fetchall():
        state = {"en-route": "en_route", "on-scene": "on_scene"}.get(p["status"], "accepted")
        conn.execute(
            "INSERT INTO assignments (incident_id, personnel_id, state, assigned_by) VALUES (?, ?, ?, 'legacy')",
            (p["assigned_incident_id"], p["id"], state),
        )
    conn.execute("PRAGMA legacy_alter_table=OFF")
    for ddl in INDEXES:
        conn.execute(ddl)
    _record_version(conn, 2)


def init_db(path=None):
    """Create or upgrade the database to SCHEMA_VERSION. Safe to call on every start."""
    conn = get_db_connection(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        version = current_version(conn)
        if version == 0:
            _create_latest(conn)
            log.info("database created at schema v%s", SCHEMA_VERSION)
        elif version == 1:
            _migrate_v1_to_v2(conn)
            log.info("database migrated v1 -> v2")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def seed_sample_data(path=None):
    """Seed login accounts once. Passwords come from RESQNET_SEED_PASSWORD or are random."""
    conn = get_db_connection(path)
    try:
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] > 0:
            return {}
        fixed = os.getenv("RESQNET_SEED_PASSWORD")
        accounts = [
            ("admin", "System Administrator", "admin", "admin@resqnet.local", None),
            ("user1", "Command Center Dispatcher", "dispatcher", "dispatch1@resqnet.local", None),
            ("user2", "Operations Manager", "dispatcher", "ops@resqnet.local", None),
            ("user3", "Dispatch Coordinator", "dispatcher", "dispatch3@resqnet.local", None),
            ("responder1", "Firefighter John", "responder", None, "Firefighter"),
            ("responder2", "Paramedic Sarah", "responder", None, "Paramedic"),
            ("responder3", "Officer Mike", "responder", None, "Police Officer"),
            ("responder4", "Hazmat Specialist Lisa", "responder", None, "Hazmat Specialist"),
            ("responder5", "EMT David", "responder", None, "Paramedic"),
        ]
        created = {}
        for username, name, role, email, personnel_role in accounts:
            password = fixed or secrets.token_urlsafe(9)
            cur = conn.execute(
                "INSERT INTO users (username, password_hash, name, role, email) VALUES (?, ?, ?, ?, ?)",
                (username, generate_password_hash(password, method=Config.PASSWORD_HASH_METHOD), name, role, email),
            )
            if personnel_role:
                conn.execute(
                    "INSERT INTO personnel (user_id, name, role, status) VALUES (?, ?, ?, 'available')",
                    (cur.lastrowid, name, personnel_role),
                )
            created[username] = password
        conn.commit()
        if not fixed:
            # Printed once on first start so the operator can log in; never stored in plain text.
            print("Seeded accounts (shown once, change them after first login):")
            for username, password in created.items():
                print(f"  {username:<12} {password}")
        return created
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
    seed_sample_data()
