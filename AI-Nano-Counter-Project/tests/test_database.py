import sqlite3
from pathlib import Path

from config.database import (
    SupabaseDatabase,
    _prepare_camera_detection_rows,
    load_database_config,
)
from models.database import init_analytics_db


def test_database_config_is_environment_driven(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgresql://test.example/db")
    monkeypatch.setenv("SQLITE_DATABASE_PATH", str(tmp_path / "app.db"))
    config = load_database_config()

    assert config.postgres_enabled
    assert config.sqlite_path == tmp_path / "app.db"


def test_analytics_database_initialization_preserves_existing_detections(tmp_path):
    database_path = tmp_path / "analytics.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute("""
            CREATE TABLE detections(
                id INTEGER PRIMARY KEY,
                user_id INTEGER,
                image_name TEXT,
                object_name TEXT,
                object_count INTEGER,
                total_objects INTEGER,
                detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        connection.execute(
            "INSERT INTO detections(user_id, image_name, object_name, object_count) "
            "VALUES (?, ?, ?, ?)",
            (12, "existing.jpg", "person", 1),
        )

    init_analytics_db(str(database_path))

    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            "SELECT user_id, image_name, object_name, object_count FROM detections"
        ).fetchall()
    assert rows == [(12, "existing.jpg", "person", 1)]


def test_schema_contains_normalized_tables_and_rls():
    schema = Path("database/schema.sql").read_text(encoding="utf-8")

    required = [
        "public.profiles",
        "public.image_uploads",
        "public.detection_results",
        "public.image_detection_counts",
        "public.camera_sessions",
        "public.camera_detection_records",
        "public.camera_proof_files",
        "public.reports",
    ]
    for table in required:
        assert table in schema
    assert "ENABLE ROW LEVEL SECURITY" in schema
    assert "auth.jwt()->>'sub' = user_id" in schema
    assert "nano-counter-images" in schema
    assert "nano-counter-camera" in schema
    assert "nano-counter-reports" in schema


def test_schema_report_retention_is_30_days():
    schema = Path("database/schema.sql").read_text(encoding="utf-8")
    assert "expires_at timestamptz NOT NULL DEFAULT (now() + interval '30 days')" in schema


def test_internal_camera_report_counter_is_not_exposed_to_authenticated_users():
    schema = Path("database/schema.sql").read_text(encoding="utf-8")
    migration = Path(
        "database/migrations/006_camera_report_sequence_hardening.sql"
    ).read_text(encoding="utf-8")

    for sql in (schema, migration):
        assert (
            "ALTER TABLE public.camera_report_sequence ENABLE ROW LEVEL SECURITY"
            in sql
        )
        assert (
            "REVOKE ALL ON TABLE public.camera_report_sequence "
            "FROM PUBLIC, anon, authenticated"
        ) in sql


def test_cloud_camera_count_reassociates_recent_boxes_and_counts_distinct_tracks():
    recent_records = [{
        "id": 41,
        "class_name": "person",
        "x1": 10,
        "y1": 10,
        "x2": 30,
        "y2": 50,
    }]
    rows = _prepare_camera_detection_rows(
        "session",
        "owner",
        [
            {"class_name": "person", "bbox": [11, 11, 31, 51]},
            {"class_name": "person", "bbox": [50, 50, 70, 90]},
            {"class_name": "person", "bbox": [80, 80, 100, 120], "tracking_id": "track-1"},
        ],
        "2026-12-15T00:00:00+00:00",
        set(),
        recent_records,
    )

    assert [row["unique_counted"] for row in rows] == [False, True, True]

    class Query:
        def select(self, _columns):
            return self

        def eq(self, _column, _value):
            return self

        def execute(self):
            return type("Response", (), {
                "data": [
                    {"class_name": "person", "tracking_id": "track-1", "unique_counted": True},
                    {"class_name": "person", "tracking_id": "track-1", "unique_counted": False},
                    {"class_name": "person", "tracking_id": "track-2", "unique_counted": True},
                ],
            })()

    database = SupabaseDatabase.__new__(SupabaseDatabase)
    database.client = type("Client", (), {"table": lambda _self, _name: Query()})()
    counts = database.get_session_counts("session", "owner")

    assert counts[0]["tracked_count"] == 2
    assert counts[0]["unique_count"] == 2


def test_new_firebase_credentials_use_google_application_credentials(monkeypatch, tmp_path):
    credential_file = tmp_path / "firebase.json"
    credential_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(credential_file))

    from dotenv import dotenv_values
    from config.database import load_database_config

    config = load_database_config()
    assert not config.supabase_service_role_key.startswith("your-")
