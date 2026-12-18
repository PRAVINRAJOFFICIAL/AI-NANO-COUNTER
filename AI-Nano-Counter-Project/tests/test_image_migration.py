from collections import Counter
from io import BytesIO
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

from PIL import Image

import tools.migrate_images_to_sqlite as image_migration
from models.camera_reports import create_camera_session, save_detection_proof
from models.database import init_db
from services.image_storage_service import ImageStorageService


def _encoded_image(format_name: str, color=(30, 60, 90)) -> bytes:
    output = BytesIO()
    Image.new("RGB", (20, 12), color).save(output, format=format_name)
    return output.getvalue()


def test_image_migration_is_verified_repeatable_and_keeps_source_files(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setattr(
        image_migration,
        "load_database_config",
        lambda: SimpleNamespace(cloud_enabled=False),
    )
    db_path = tmp_path / "application.db"
    analytics_path = tmp_path / "analytics.db"
    upload_folder = tmp_path / "uploads"
    output_folder = tmp_path / "output"
    proof_root = tmp_path / "static"
    proof_folder = proof_root / "camera_proofs"
    upload_folder.mkdir()
    output_folder.mkdir()
    init_db(str(db_path))

    detection_id = uuid4().hex
    upload_bytes = _encoded_image("PNG")
    output_bytes = _encoded_image("JPEG", color=(80, 40, 20))
    upload_path = upload_folder / f"{detection_id}.png"
    output_path = output_folder / f"{detection_id}.jpg"
    upload_path.write_bytes(upload_bytes)
    output_path.write_bytes(output_bytes)
    with sqlite3.connect(analytics_path) as connection:
        connection.execute(
            """
            CREATE TABLE detections(
                id INTEGER PRIMARY KEY,
                user_id TEXT,
                image_name TEXT,
                object_name TEXT,
                object_count INTEGER,
                total_objects INTEGER
            )
            """
        )
        connection.execute(
            "INSERT INTO detections(user_id, image_name) VALUES(?, ?)",
            ("migration-owner", f"{detection_id}_photo.png"),
        )

    camera_session = create_camera_session("migration-owner", str(db_path))
    filename = "proof.jpg"
    session_folder = proof_folder / camera_session["session_id"]
    session_folder.mkdir(parents=True)
    proof_bytes = _encoded_image("JPEG", color=(100, 110, 120))
    (session_folder / filename).write_bytes(proof_bytes)
    save_detection_proof(
        camera_session["session_id"],
        f"camera_proofs/{camera_session['session_id']}/{filename}",
        Counter(),
        [],
        db_path=str(db_path),
    )

    inputs = {
        "db_path": db_path,
        "analytics_path": analytics_path,
        "upload_folders": [upload_folder],
        "output_folders": [output_folder],
        "proof_folder": proof_folder,
        "max_image_bytes": 1024 * 1024,
    }
    dry_run = image_migration.migrate_images(**inputs, apply=False)
    assert dry_run.successful == 3
    assert dry_run.failed == 0
    assert dry_run.skipped == 0
    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM stored_images").fetchone()[0] == 0

    applied = image_migration.migrate_images(**inputs, apply=True)
    assert applied.successful == 3
    assert applied.failed == 0
    assert applied.skipped == 0
    assert upload_path.read_bytes() == upload_bytes
    assert output_path.read_bytes() == output_bytes
    assert (session_folder / filename).read_bytes() == proof_bytes

    service = ImageStorageService(db_path)
    with sqlite3.connect(db_path) as connection:
        rows = connection.execute(
            """
            SELECT image_category, image_variant, image_blob, report_id
            FROM stored_images
            ORDER BY image_variant
            """
        ).fetchall()
        linked_proof = connection.execute(
            "SELECT stored_image_id FROM detection_proofs"
        ).fetchone()[0]
        image_ids = connection.execute(
            "SELECT image_id FROM stored_images"
        ).fetchall()
    assert len(rows) == 3
    assert {row[1] for row in rows} == {"original", "processed", "proof"}
    assert all(
        service.verify_image_integrity(image_id, "migration-owner")
        for (image_id,) in image_ids
    )
    assert any(row[2] == upload_bytes for row in rows)
    assert any(row[2] == output_bytes for row in rows)
    assert any(
        row[2] == proof_bytes and row[3] == camera_session["session_id"]
        for row in rows
    )
    assert linked_proof

    repeated = image_migration.migrate_images(**inputs, apply=True)
    assert repeated.successful == 0
    assert repeated.failed == 0
    assert repeated.skipped == 3
    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM stored_images").fetchone()[0] == 3
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
