import hashlib
import sqlite3

import pytest

from models.camera_reports import (
    cleanup_expired_camera_data,
    create_camera_session,
    delete_camera_session,
    finish_camera_session,
)
from models.database import init_db
from services.report_file_storage_service import ReportFileStorageService


def test_report_files_are_persisted_as_owner_scoped_sqlite_blobs(tmp_path):
    database_path = tmp_path / "reports.db"
    init_db(str(database_path))
    camera_session = create_camera_session("owner", str(database_path))
    service = ReportFileStorageService(database_path)
    report_bytes = b"%PDF-1.4 test report"

    metadata = service.save_report(
        "owner",
        camera_session["session_id"],
        "pdf",
        report_bytes,
        camera_session["public_report_id"],
    )
    saved = service.get_report(
        "owner",
        camera_session["session_id"],
        "pdf",
    )

    assert metadata["filename"].endswith(".pdf")
    assert saved["report_blob"] == report_bytes
    assert saved["size_bytes"] == len(report_bytes)
    assert saved["sha256"] == hashlib.sha256(report_bytes).hexdigest()
    assert service.get_report(
        "another-user",
        camera_session["session_id"],
        "pdf",
    ) is None

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT report_blob FROM stored_reports"
        ).fetchone()[0] == report_bytes


def test_report_files_enforce_owner_and_delete_with_camera_report(tmp_path):
    database_path = tmp_path / "reports.db"
    init_db(str(database_path))
    camera_session = create_camera_session("owner", str(database_path))
    service = ReportFileStorageService(database_path)
    session_id = camera_session["session_id"]

    service.save_report("owner", session_id, "csv", b"report,data", "REPORT-1")

    with pytest.raises(PermissionError, match="does not belong"):
        service.save_report("another-user", session_id, "pdf", b"pdf", "REPORT-1")

    assert delete_camera_session(session_id, "owner", str(database_path))[0]
    assert service.delete_session_reports(session_id, "owner") == 0
    assert service.get_report("owner", session_id, "csv") is None


def test_report_files_expire_with_their_camera_session(tmp_path):
    database_path = tmp_path / "reports.db"
    proof_folder = tmp_path / "proofs"
    init_db(str(database_path))
    camera_session = create_camera_session("owner", str(database_path))
    service = ReportFileStorageService(database_path)
    session_id = camera_session["session_id"]
    service.save_report("owner", session_id, "pdf", b"pdf", "REPORT-1")
    finish_camera_session(session_id, db_path=str(database_path))

    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE camera_sessions SET created_at = ? WHERE session_id = ?",
            ("2020-01-01T00:00:00+00:00", session_id),
        )

    cleanup_expired_camera_data(
        proof_folder,
        str(database_path),
        retention_days=30,
    )

    assert service.get_report("owner", session_id, "pdf") is None
