import os
import re
import sqlite3
from datetime import datetime, timezone

DEFAULT_DB_PATH = os.path.join("database", "app.db")


def get_db_connection(db_path=DEFAULT_DB_PATH):
    directory = os.path.dirname(db_path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_analytics_db(db_path):
    directory = os.path.dirname(db_path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS detections(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            image_name TEXT,
            object_name TEXT,
            object_count INTEGER,
            total_objects INTEGER,
            detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_image_storage_schema(cursor):
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS image_detection_runs(
        detection_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        image_name TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_image_detection_runs_user_created
    ON image_detection_runs(user_id, created_at DESC)
    """)
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS stored_images(
        image_id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        filename TEXT NOT NULL,
        mime_type TEXT NOT NULL,
        size_bytes INTEGER NOT NULL CHECK (size_bytes > 0),
        image_blob BLOB NOT NULL CHECK (length(image_blob) = size_bytes),
        image_category TEXT NOT NULL CHECK (
            image_category IN ('upload', 'camera_proof', 'report_proof')
        ),
        detection_id TEXT REFERENCES image_detection_runs(detection_id)
            ON DELETE CASCADE,
        report_id TEXT REFERENCES camera_sessions(session_id)
            ON DELETE CASCADE,
        image_variant TEXT NOT NULL CHECK (
            image_variant IN ('original', 'processed', 'proof', 'report')
        ),
        sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
        source_key TEXT UNIQUE,
        created_at TEXT NOT NULL
    )
    """)

    proof_columns = {
        row["name"]
        for row in cursor.execute(
            "PRAGMA table_info(detection_proofs)"
        ).fetchall()
    }
    if "stored_image_id" not in proof_columns:
        cursor.execute("""
        ALTER TABLE detection_proofs
        ADD COLUMN stored_image_id TEXT
            REFERENCES stored_images(image_id) ON DELETE SET NULL
        """)

    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_stored_images_user_created
    ON stored_images(user_id, created_at DESC, image_id DESC)
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_stored_images_user_category_created
    ON stored_images(user_id, image_category, created_at DESC, image_id DESC)
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_stored_images_detection_variant
    ON stored_images(detection_id, image_variant)
    """)
    cursor.execute("""
    CREATE UNIQUE INDEX IF NOT EXISTS idx_stored_images_detection_variant_unique
    ON stored_images(detection_id, image_variant)
    WHERE detection_id IS NOT NULL AND image_category = 'upload'
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_stored_images_report_category
    ON stored_images(report_id, image_category)
    """)
    cursor.execute("""
    CREATE INDEX IF NOT EXISTS idx_detection_proofs_stored_image
    ON detection_proofs(stored_image_id)
    """)


def init_image_storage_schema(db_path=DEFAULT_DB_PATH):
    conn = get_db_connection(db_path)
    try:
        existing_tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        required_tables = {
            "camera_sessions",
            "detection_records",
            "detection_proofs",
        }
        if not required_tables.issubset(existing_tables):
            raise RuntimeError(
                "Initialize the existing application database before importing images."
            )
        conn.execute("BEGIN IMMEDIATE")
        _ensure_image_storage_schema(conn.cursor())
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path=DEFAULT_DB_PATH):
    conn = get_db_connection(db_path)
    try:
        cursor = conn.cursor()

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            email TEXT UNIQUE,
            password TEXT
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS profile_ids(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            firebase_uid TEXT UNIQUE NOT NULL,
            profile_id TEXT UNIQUE NOT NULL
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS camera_sessions(
            session_id TEXT PRIMARY KEY,
            public_report_id TEXT UNIQUE,
            user_id TEXT NOT NULL,
            started_at TEXT NOT NULL,
            created_at TEXT,
            ended_at TEXT,
            status TEXT NOT NULL CHECK (
                status IN ('running', 'completed', 'interrupted', 'error')
            ),
            total_detection_events INTEGER NOT NULL DEFAULT 0
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS stored_reports(
            session_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            report_format TEXT NOT NULL CHECK (report_format IN ('csv', 'pdf')),
            filename TEXT NOT NULL,
            content_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL CHECK (size_bytes > 0),
            report_blob BLOB NOT NULL CHECK (length(report_blob) = size_bytes),
            sha256 TEXT NOT NULL CHECK (length(sha256) = 64),
            created_at TEXT NOT NULL,
            PRIMARY KEY(session_id, report_format)
        )
        """)

        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_stored_reports_user_created
        ON stored_reports(user_id, created_at DESC)
        """)

        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_camera_sessions_user_started
        ON camera_sessions(user_id, started_at DESC)
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS detection_records(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL REFERENCES camera_sessions(session_id)
                ON DELETE CASCADE,
            detected_at TEXT NOT NULL,
            class_name TEXT NOT NULL,
            confidence REAL NOT NULL,
            class_id INTEGER,
            x1 REAL NOT NULL,
            y1 REAL NOT NULL,
            x2 REAL NOT NULL,
            y2 REAL NOT NULL,
            tracking_id TEXT,
            unique_counted INTEGER NOT NULL DEFAULT 0
                CHECK (unique_counted IN (0, 1))
        )
        """)

        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_detection_records_session
        ON detection_records(session_id, detected_at)
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS camera_session_counts(
            session_id TEXT NOT NULL REFERENCES camera_sessions(session_id)
                ON DELETE CASCADE,
            class_name TEXT NOT NULL,
            unique_count INTEGER NOT NULL DEFAULT 0,
            tracked_count INTEGER NOT NULL DEFAULT 0,
            fallback_count INTEGER NOT NULL DEFAULT 0,
            raw_event_count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(session_id, class_name)
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS detection_proofs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL REFERENCES camera_sessions(session_id)
                ON DELETE CASCADE,
            image_path TEXT NOT NULL UNIQUE,
            captured_at TEXT NOT NULL,
            created_at TEXT,
            labels_json TEXT NOT NULL
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS tracked_objects(
            session_id TEXT NOT NULL REFERENCES camera_sessions(session_id)
                ON DELETE CASCADE,
            tracking_id TEXT NOT NULL,
            class_name TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            PRIMARY KEY(session_id, tracking_id)
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS fallback_objects(
            session_id TEXT NOT NULL REFERENCES camera_sessions(session_id)
                ON DELETE CASCADE,
            fallback_id TEXT NOT NULL,
            class_name TEXT NOT NULL,
            x1 REAL NOT NULL,
            y1 REAL NOT NULL,
            x2 REAL NOT NULL,
            y2 REAL NOT NULL,
            last_seen_at TEXT NOT NULL,
            PRIMARY KEY(session_id, fallback_id)
        )
        """)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS camera_track_aliases(
            session_id TEXT NOT NULL,
            class_name TEXT NOT NULL,
            tracking_id TEXT NOT NULL,
            identity_id TEXT NOT NULL,
            PRIMARY KEY(session_id, class_name, tracking_id),
            FOREIGN KEY(session_id, identity_id)
                REFERENCES fallback_objects(session_id, fallback_id)
                ON DELETE CASCADE
        )
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_fallback_objects_match
        ON fallback_objects(session_id, class_name, last_seen_at)
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS camera_report_sequence(
            singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
            next_number INTEGER NOT NULL
        )
        """)
        cursor.execute("""
        INSERT OR IGNORE INTO camera_report_sequence(singleton, next_number)
        VALUES (1, 1)
        """)

        migrations = (
            ("camera_sessions", "created_at", "TEXT"),
            ("camera_sessions", "public_report_id", "TEXT"),
            ("detection_proofs", "created_at", "TEXT"),
            ("detection_records", "class_id", "INTEGER"),
            ("camera_session_counts", "tracked_count", "INTEGER NOT NULL DEFAULT 0"),
            ("camera_session_counts", "fallback_count", "INTEGER NOT NULL DEFAULT 0"),
        )
        for table, column, declaration in migrations:
            columns = {
                row["name"]
                for row in cursor.execute(f"PRAGMA table_info({table})").fetchall()
            }
            if column not in columns:
                cursor.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} {declaration}"
                )

        cursor.execute("""
        UPDATE camera_session_counts
        SET tracked_count = unique_count
        WHERE tracked_count = 0 AND fallback_count = 0 AND unique_count > 0
        """)

        cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_camera_sessions_public_report_id
        ON camera_sessions(public_report_id)
        WHERE public_report_id IS NOT NULL
        """)

        sequence_row = cursor.execute(
            "SELECT next_number FROM camera_report_sequence WHERE singleton = 1"
        ).fetchone()
        next_number = int(sequence_row["next_number"])
        existing_ids = cursor.execute(
            "SELECT public_report_id FROM camera_sessions "
            "WHERE public_report_id IS NOT NULL"
        ).fetchall()
        for row in existing_ids:
            match = re.fullmatch(r"REPORT-(\d+)", row["public_report_id"])
            if match:
                next_number = max(next_number, int(match.group(1)) + 1)

        legacy_sessions = cursor.execute(
            """
            SELECT session_id
            FROM camera_sessions
            WHERE public_report_id IS NULL
            ORDER BY started_at, session_id
            """
        ).fetchall()
        for row in legacy_sessions:
            cursor.execute(
                "UPDATE camera_sessions SET public_report_id = ? WHERE session_id = ?",
                (f"REPORT-{next_number:03d}", row["session_id"]),
            )
            next_number += 1
        cursor.execute(
            """
            UPDATE camera_report_sequence
            SET next_number = ?
            WHERE singleton = 1
            """,
            (next_number,),
        )

        cursor.execute("""
        UPDATE camera_sessions
        SET created_at = started_at
        WHERE created_at IS NULL
        """)
        cursor.execute("""
        UPDATE detection_proofs
        SET created_at = captured_at
        WHERE created_at IS NULL
        """)

        _ensure_image_storage_schema(cursor)

        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_camera_sessions_created
        ON camera_sessions(created_at)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_detection_proofs_session
        ON detection_proofs(session_id, captured_at)
        """)
        cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_detection_proofs_created
        ON detection_proofs(created_at)
        """)

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def recover_running_camera_sessions(db_path=DEFAULT_DB_PATH):
    conn = get_db_connection(db_path)
    try:
        conn.execute(
            """
            UPDATE camera_sessions
            SET status = 'interrupted', ended_at = COALESCE(ended_at, ?)
            WHERE status = 'running'
            """,
            (datetime.now(timezone.utc).isoformat(timespec="seconds"),),
        )
        conn.execute(
            "DROP INDEX IF EXISTS idx_camera_sessions_single_active"
        )
        conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_camera_sessions_user_active
        ON camera_sessions(user_id)
        WHERE status = 'running'
        """)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_or_create_profile_id(firebase_uid, db_path=DEFAULT_DB_PATH):
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        while True:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.cursor()
            cursor.execute(
                "SELECT profile_id FROM profile_ids WHERE firebase_uid = ?",
                (firebase_uid,),
            )
            existing = cursor.fetchone()
            if existing:
                profile_id = existing["profile_id"]
                conn.commit()
                return profile_id

            cursor.execute(
                "SELECT profile_id FROM profile_ids WHERE profile_id LIKE 'PR-%'"
            )
            existing_ids = [row["profile_id"] for row in cursor.fetchall()]

            max_number = 0
            for profile_id in existing_ids:
                if profile_id.startswith("PR-"):
                    try:
                        number = int(profile_id.replace("PR-", ""))
                        if number > max_number:
                            max_number = number
                    except ValueError:
                        continue

            next_number = max_number + 1
            profile_id = f"PR-{next_number:03d}"
            while profile_id in existing_ids:
                next_number += 1
                profile_id = f"PR-{next_number:03d}"

            try:
                cursor.execute(
                    "INSERT INTO profile_ids (firebase_uid, profile_id) VALUES (?, ?)",
                    (firebase_uid, profile_id),
                )
                conn.commit()
                return profile_id
            except sqlite3.IntegrityError:
                conn.rollback()
                continue
    finally:
        conn.close()