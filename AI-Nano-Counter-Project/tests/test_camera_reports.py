import csv
import io
import sqlite3
import os
import threading
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

import app as flask_app
import ai.detector as detector
from models.camera_reports import (
    cleanup_expired_camera_data,
    create_camera_session,
    delete_camera_session,
    finish_camera_session,
    format_ist_timestamp,
    get_camera_session,
    get_session_counts,
    record_detection_batch,
    record_detection_events,
    save_detection_proof,
)
from models.database import init_db, recover_running_camera_sessions
from services.image_storage_service import ImageStorageService


@pytest.fixture
def camera_client(monkeypatch, tmp_path):
    db_path = str(tmp_path / "camera-reports.db")
    proof_folder = str(tmp_path / "static" / "camera_proofs")
    init_db(db_path)
    recover_running_camera_sessions(db_path)
    monkeypatch.setitem(flask_app.app.config, "DATABASE", db_path)
    monkeypatch.setitem(flask_app.app.config, "CAMERA_PROOF_FOLDER", proof_folder)
    monkeypatch.setitem(flask_app.app.config, "CAMERA_PROOF_INTERVAL_SECONDS", 1.0)
    monkeypatch.setitem(flask_app.app.config, "CAMERA_FRAME_INTERVAL_SECONDS", 0.0)
    with flask_app.camera_session_lock:
        flask_app.browser_camera_sessions.clear()
    monkeypatch.setattr(detector, "camera_state", "idle")
    monkeypatch.setattr(detector, "camera_error", None)
    with flask_app.app.test_client() as client:
        with client.session_transaction() as browser_session:
            browser_session["user"] = {
                "uid": "report-test-user",
                "user_id": "report-test-user",
                "firebase_authenticated": True,
            }
        yield client, db_path, proof_folder
    with flask_app.camera_session_lock:
        states = list(flask_app.browser_camera_sessions.values())
        flask_app.browser_camera_sessions.clear()
    for state in states:
        try:
            state.persister.flush()
        except RuntimeError:
            pass
        if state.capacity_slot_held:
            state.capacity_slot_held = False
            flask_app.camera_session_slots.release()


def _mock_yolo_model(monkeypatch):
    class Box:
        cls = np.array([0])
        conf = np.array([0.91])
        xyxy = np.array([[5, 7, 28, 43]], dtype=np.float32)

    class Result:
        names = {0: "person"}
        boxes = [Box()]

    class Model:
        def predict(self, **_kwargs):
            return [Result()]

    monkeypatch.setattr(detector, "_get_model", lambda: Model())
    monkeypatch.setattr(
        flask_app,
        "get_live_status",
        lambda: {"model_loaded": True},
    )


def _jpeg_frame(width=64, height=48):
    encoded, image = cv2.imencode(
        ".jpg",
        np.zeros((height, width, 3), dtype=np.uint8),
    )
    assert encoded
    return image.tobytes()


def test_detection_records_distinguish_unique_tracks_from_raw_events(tmp_path):
    db_path = str(tmp_path / "records.db")
    init_db(db_path)
    camera_session = create_camera_session("owner", db_path)
    observation = {
        "class_name": "person",
        "confidence": 0.93,
        "bbox": [10, 12, 30, 42],
        "tracking_id": "track-1",
    }

    assert record_detection_events(camera_session["session_id"], [observation], db_path)
    assert not record_detection_events(camera_session["session_id"], [observation], db_path)

    counts = get_session_counts(camera_session["session_id"], db_path)
    assert counts == [{
        "class_name": "person",
        "unique_count": 1,
        "tracked_count": 1,
        "fallback_count": 0,
        "raw_event_count": 2,
        "unique_person_estimate": 1,
        "tracker_id_count": 1,
        "detection_observations": 2,
    }]
    report = get_camera_session(camera_session["session_id"], "owner", db_path)
    assert report["total_unique_objects"] == 1
    assert report["total_detection_events"] == 2

    conn = sqlite3.connect(db_path)
    detection = conn.execute(
        """
        SELECT confidence, x1, y1, x2, y2, tracking_id, unique_counted
        FROM detection_records WHERE session_id = ?
        ORDER BY id LIMIT 1
        """,
        (camera_session["session_id"],),
    ).fetchone()
    conn.close()
    assert detection == (0.93, 10.0, 12.0, 30.0, 42.0, "track-1", 1)


def test_cell_phone_fallback_counts_distinct_boxes_and_deduplicates_same_object(tmp_path):
    db_path = str(tmp_path / "phone-fallback.db")
    init_db(db_path)
    camera_session = create_camera_session("owner", db_path)
    session_id = camera_session["session_id"]
    frames = [
        ("2026-10-15T04:00:00+00:00", [{
            "class_name": "Cell Phone",
            "class_id": 67,
            "confidence": 0.91,
            "bbox": [0, 0, 20, 30],
            "tracking_id": None,
        }]),
        ("2026-10-15T04:00:00.400+00:00", [{
            "class_name": "cell_phone",
            "class_id": 67,
            "confidence": 0.88,
            "bbox": [1, 0, 21, 30],
            "tracking_id": None,
        }]),
        ("2026-10-15T04:00:00.800+00:00", [
            {
                "class_name": "cell phone",
                "class_id": 67,
                "confidence": 0.9,
                "bbox": [2, 0, 22, 30],
                "tracking_id": None,
            },
            {
                "class_name": "cell phone",
                "class_id": 67,
                "confidence": 0.87,
                "bbox": [40, 0, 60, 30],
                "tracking_id": None,
            },
        ]),
    ]

    assert record_detection_batch(session_id, frames, db_path)

    counts = get_session_counts(session_id, db_path)
    assert counts == [{
        "class_name": "cell phone",
        "unique_count": 2,
        "tracked_count": 0,
        "fallback_count": 2,
        "raw_event_count": 4,
        "unique_person_estimate": 0,
        "tracker_id_count": 0,
        "detection_observations": 4,
    }]
    report = get_camera_session(session_id, "owner", db_path)
    assert report["total_unique_objects"] == 2
    assert report["total_detection_events"] == 4

    conn = sqlite3.connect(db_path)
    stored = conn.execute(
        """
        SELECT class_name, class_id, confidence, tracking_id, unique_counted
        FROM detection_records
        WHERE session_id = ?
        ORDER BY id
        """,
        (session_id,),
    ).fetchall()
    conn.close()
    assert stored == [
        ("cell phone", 67, 0.91, None, 1),
        ("cell phone", 67, 0.88, None, 0),
        ("cell phone", 67, 0.9, None, 0),
        ("cell phone", 67, 0.87, None, 1),
    ]


def test_tracker_id_switch_and_short_occlusion_keep_one_person_estimate(tmp_path):
    db_path = str(tmp_path / "person-id-switch.db")
    init_db(db_path)
    camera_session = create_camera_session("owner", db_path)
    session_id = camera_session["session_id"]

    def person(tracking_id, x, y=0):
        return {
            "class_name": "person",
            "class_id": 0,
            "confidence": 0.9,
            "bbox": [x, y, x + 20, y + 40],
            "tracking_id": tracking_id,
        }

    frames = [
        ("2026-10-15T04:00:00+00:00", [
            person("1", 0), person("2", 40), person("3", 80),
            person("4", 120), person("5", 160),
        ]),
        ("2026-10-15T04:00:00.500+00:00", [
            person("11", 1), person("12", 41), person("13", 81),
            person("14", 121),
        ]),
        ("2026-10-15T04:00:04.500+00:00", [
            person("21", 2), person("22", 42), person("23", 82),
            person("24", 122), person("25", 162),
        ]),
    ]

    assert record_detection_batch(session_id, frames, db_path)

    counts = get_session_counts(session_id, db_path)
    assert counts == [{
        "class_name": "person",
        "unique_count": 5,
        "tracked_count": 14,
        "fallback_count": 0,
        "raw_event_count": 14,
        "unique_person_estimate": 5,
        "tracker_id_count": 14,
        "detection_observations": 14,
    }]
    report = get_camera_session(session_id, "owner", db_path)
    assert report["total_unique_objects"] == 5
    assert report["total_detection_events"] == 14


def test_duplicate_same_frame_tracker_id_is_one_observation(tmp_path):
    db_path = str(tmp_path / "duplicate-frame-track.db")
    init_db(db_path)
    camera_session = create_camera_session("owner", db_path)
    duplicate = {
        "class_name": "person",
        "class_id": 0,
        "confidence": 0.9,
        "bbox": [1, 2, 30, 50],
        "tracking_id": "same-track",
    }

    record_detection_batch(
        camera_session["session_id"],
        [("2026-10-15T04:00:00+00:00", [duplicate, duplicate])],
        db_path,
    )

    assert get_session_counts(camera_session["session_id"], db_path) == [{
        "class_name": "person",
        "unique_count": 1,
        "tracked_count": 1,
        "fallback_count": 0,
        "raw_event_count": 1,
        "unique_person_estimate": 1,
        "tracker_id_count": 1,
        "detection_observations": 1,
    }]


def test_stable_tracker_id_after_long_gap_keeps_one_identity(tmp_path):
    db_path = str(tmp_path / "recycled-track-id.db")
    init_db(db_path)
    camera_session = create_camera_session("owner", db_path)

    def person(x):
        return {
            "class_name": "person",
            "class_id": 0,
            "confidence": 0.9,
            "bbox": [x, 0, x + 20, 40],
            "tracking_id": "reused-id",
        }

    record_detection_batch(
        camera_session["session_id"],
        [
            ("2026-10-15T04:00:00+00:00", [person(0)]),
            ("2026-10-15T04:00:06+00:00", [person(100)]),
        ],
        db_path,
    )
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        UPDATE camera_session_counts
        SET unique_count = 7
        WHERE session_id = ? AND class_name = 'person'
        """,
        (camera_session["session_id"],),
    )
    conn.commit()
    conn.close()

    assert get_session_counts(camera_session["session_id"], db_path) == [{
        "class_name": "person",
        "unique_count": 1,
        "tracked_count": 1,
        "fallback_count": 0,
        "raw_event_count": 2,
        "unique_person_estimate": 1,
        "tracker_id_count": 1,
        "detection_observations": 2,
    }]
    report = get_camera_session(
        camera_session["session_id"],
        "owner",
        db_path,
    )
    assert report["total_unique_objects"] == 1


def test_new_tracker_id_after_long_gap_starts_new_identity(tmp_path):
    db_path = str(tmp_path / "new-track-after-gap.db")
    init_db(db_path)
    camera_session = create_camera_session("owner", db_path)

    def person(tracking_id, x):
        return {
            "class_name": "person",
            "class_id": 0,
            "confidence": 0.9,
            "bbox": [x, 0, x + 20, 40],
            "tracking_id": tracking_id,
        }

    record_detection_batch(
        camera_session["session_id"],
        [
            ("2026-10-15T04:00:00+00:00", [person("first", 0)]),
            ("2026-10-15T04:00:06+00:00", [person("second", 100)]),
        ],
        db_path,
    )

    counts = get_session_counts(camera_session["session_id"], db_path)
    assert counts[0]["unique_count"] == 2
    assert counts[0]["tracked_count"] == 2


def test_fallback_detection_is_reconciled_when_tracker_id_appears(tmp_path):
    db_path = str(tmp_path / "fallback-to-track.db")
    init_db(db_path)
    camera_session = create_camera_session("owner", db_path)

    def person(tracking_id):
        return {
            "class_name": "person",
            "class_id": 0,
            "confidence": 0.9,
            "bbox": [10, 10, 40, 60],
            "tracking_id": tracking_id,
        }

    record_detection_batch(
        camera_session["session_id"],
        [
            ("2026-10-15T04:00:00+00:00", [person(None)]),
            ("2026-10-15T04:00:00.400+00:00", [person("track-1")]),
            ("2026-10-15T04:00:00.800+00:00", [person("track-2")]),
        ],
        db_path,
    )

    counts = get_session_counts(camera_session["session_id"], db_path)
    assert counts[0]["unique_count"] == 1
    assert counts[0]["tracked_count"] == 2
    assert counts[0]["fallback_count"] == 1


def test_pdf_totals_and_class_counts_match_persisted_session(camera_client, monkeypatch):
    client, db_path, _proof_folder = camera_client
    camera_session = create_camera_session("report-test-user", db_path)
    session_id = camera_session["session_id"]
    person = {
        "class_name": "person",
        "class_id": 0,
        "confidence": 0.9,
        "bbox": [10, 10, 30, 50],
        "tracking_id": "person-1",
    }
    switched_id = {**person, "tracking_id": "person-2"}
    record_detection_batch(
        session_id,
        [
            ("2026-10-15T04:00:00+00:00", [person]),
            ("2026-10-15T04:00:00.400+00:00", [switched_id]),
        ],
        db_path,
    )
    finish_camera_session(session_id, db_path=db_path)

    from reportlab import platypus

    original_table = platypus.Table
    captured_tables = []
    captured_table_options = []

    def capture_table(rows, *args, **kwargs):
        captured_tables.append(rows)
        captured_table_options.append(kwargs)
        return original_table(rows, *args, **kwargs)

    monkeypatch.setattr(platypus, "Table", capture_table)
    response = client.get(f"/camera/reports/{session_id}/download.pdf")

    assert response.status_code == 200
    assert response.data.startswith(b"%PDF")
    assert response.mimetype == "application/pdf"
    assert response.headers["Content-Disposition"].endswith(
        f'filename={camera_session["public_report_id"]}.pdf'
    )

    def plain_text(cell):
        return cell.getPlainText() if hasattr(cell, "getPlainText") else str(cell)

    detail_rows = [
        [plain_text(cell) for cell in row]
        for row in captured_tables[0]
    ]
    category_rows = [
        [plain_text(cell) for cell in row]
        for row in captured_tables[1]
    ]
    assert ["Estimated unique objects", "1"] in detail_rows
    assert ["Detection mode", "Live Camera"] in detail_rows
    assert category_rows[0] == [
        "Object category",
        "Unique count estimate",
        "Average confidence",
    ]
    assert category_rows[1] == ["Person", "1", "90.0%"]
    assert captured_table_options[1]["repeatRows"] == 1
    assert not any(
        heading in cell
        for row in detail_rows + category_rows
        for cell in row
        for heading in (
            "Tracker ID count",
            "Fallback-only starts",
            "Detection observations",
        )
    )


def test_cloud_camera_pdf_embeds_private_proof_and_links_report_session(
    camera_client,
    monkeypatch,
):
    client, _db_path, _proof_folder = camera_client
    stored = {}
    proof_image = _jpeg_frame(96, 64)
    report = {
        "started_at": "2026-12-15T00:00:00+00:00",
        "ended_at": "2026-12-15T00:00:01+00:00",
        "duration": "1s",
        "status": "completed",
        "public_report_id": "REPORT-101",
        "total_unique_objects": 1,
        "total_detection_events": 1,
        "counts": [{
            "class_name": "person",
            "unique_count": 1,
            "tracked_count": 0,
            "fallback_count": 1,
            "raw_event_count": 1,
        }],
        "average_confidences": {},
        "proofs": [{
            "storage_bucket": "camera",
            "storage_path": "report-test-user/session/proof.jpg",
        }],
        "proof_count": 1,
    }

    class FakeStorage:
        config = SimpleNamespace(enabled=True)

        def download(self, bucket, path):
            stored["download"] = (bucket, path)
            return proof_image

    monkeypatch.setattr(flask_app, "_get_camera_report", lambda *_args: report)
    monkeypatch.setattr(flask_app, "StorageService", FakeStorage)

    class FakeReportFiles:
        def save_report(self, user_id, session_id, report_format, data, report_id):
            stored["saved_report"] = (
                user_id,
                session_id,
                report_format,
                data.startswith(b"%PDF"),
                report_id,
            )

    monkeypatch.setattr(
        flask_app,
        "_report_file_storage_service",
        lambda: FakeReportFiles(),
    )
    monkeypatch.setattr(flask_app, "_cloud_database_enabled", lambda: True)

    response = client.get("/camera/reports/session/download.pdf")

    assert response.status_code == 200
    assert response.mimetype == "application/pdf"
    assert response.data.startswith(b"%PDF")
    assert stored["download"] == (
        "camera",
        "report-test-user/session/proof.jpg",
    )
    assert stored["saved_report"] == (
        "report-test-user",
        "session",
        "pdf",
        True,
        "REPORT-101",
    )


def test_cloud_camera_proofs_are_served_from_sqlite_blobs(
    camera_client,
    monkeypatch,
):
    client, db_path, _proof_folder = camera_client
    image_bytes = _jpeg_frame()
    stored_image = ImageStorageService(db_path).save_image(
        "report-test-user",
        image_bytes,
        "proof.jpg",
        "image/jpeg",
        "camera_proof",
        image_variant="proof",
        source_key="camera-session:cloud-session:proof.jpg",
    )

    class FakeCloudDatabase:
        def get_proof(self, proof_id, user_id):
            assert proof_id == 17
            assert user_id == "report-test-user"
            return {
                "storage_bucket": "sqlite",
                "storage_path": stored_image["image_id"],
            }

    monkeypatch.setattr(flask_app, "_cloud_database_enabled", lambda: True)
    monkeypatch.setattr(
        flask_app,
        "SupabaseDatabase",
        lambda: FakeCloudDatabase(),
    )

    view = client.get("/camera/proofs/17/view")
    download = client.get("/camera/proofs/17/download")

    assert view.status_code == 200
    assert view.data == image_bytes
    assert download.status_code == 200
    assert download.data == image_bytes
    assert download.headers["Content-Disposition"].endswith(
        'filename=proof-17.jpg'
    )


def test_pdf_layout_repeats_watermark_and_includes_notice_and_closing(
    camera_client,
    monkeypatch,
):
    client, db_path, proof_folder = camera_client
    camera_session = create_camera_session("report-test-user", db_path)
    session_id = camera_session["session_id"]
    session_folder = Path(proof_folder) / session_id
    session_folder.mkdir(parents=True)
    encoded, image_bytes = cv2.imencode(
        ".jpg",
        np.full((160, 240, 3), 190, dtype=np.uint8),
    )
    assert encoded
    from reportlab import platypus

    original_image = platypus.Image
    captured_images = []

    def capture_image(*args, **kwargs):
        image = original_image(*args, **kwargs)
        captured_images.append(image)
        return image

    monkeypatch.setattr(platypus, "Image", capture_image)

    detection = {
        "class_name": "person",
        "class_id": 0,
        "confidence": 0.88,
        "bbox": [10, 12, 80, 130],
        "tracking_id": "person-1",
    }
    for index in range(12):
        filename = f"proof-{index}.jpg"
        (session_folder / filename).write_bytes(image_bytes.tobytes())
        save_detection_proof(
            session_id,
            f"camera_proofs/{session_id}/{filename}",
            Counter({"person": 1}),
            [detection],
            db_path,
            captured_at=f"2026-10-15T04:00:{index:02d}+00:00",
        )
    finish_camera_session(session_id, db_path=db_path)

    original_callback = flask_app._draw_camera_report_page
    rendered_pages = []

    def capture_page(canvas, document):
        rendered_pages.append(document.page)
        original_callback(canvas, document)

    monkeypatch.setattr(flask_app, "_draw_camera_report_page", capture_page)
    response = client.get(f"/camera/reports/{session_id}/download.pdf")

    assert response.status_code == 200
    page_count = len(rendered_pages)
    assert page_count > 1
    assert rendered_pages == list(range(1, page_count + 1))
    assert captured_images
    assert all(
        abs(image.drawWidth / image.drawHeight - 1.5) < 0.01
        for image in captured_images
    )
    assert response.data.count(b"AI NANO COUNTER") >= page_count
    assert b"IMPORTANT NOTICE:" in response.data
    assert b"automatically deleted after 30 days" in response.data
    assert b"THANK YOU FOR VISITING OUR SITE" in response.data


def test_reports_page_lists_saved_camera_sessions_and_pdf_download(
    camera_client,
):
    client, db_path, _proof_folder = camera_client
    camera_session = create_camera_session("report-test-user", db_path)
    record_detection_events(
        camera_session["session_id"],
        [{
            "class_name": "person",
            "class_id": 0,
            "confidence": 0.91,
            "bbox": [10, 12, 30, 42],
            "tracking_id": "person-1",
        }],
        db_path,
    )
    finish_camera_session(camera_session["session_id"], db_path=db_path)

    page = client.get("/reports")

    assert page.status_code == 200
    assert camera_session["public_report_id"].encode() in page.data
    assert b"person" in page.data
    assert b"Download PDF" in page.data
    assert (
        f"/camera/reports/{camera_session['session_id']}/download.pdf".encode()
        in page.data
    )
    pdf = client.get(
        f"/camera/reports/{camera_session['session_id']}/download.pdf"
    )
    assert pdf.status_code == 200
    assert pdf.mimetype == "application/pdf"
    assert pdf.data.startswith(b"%PDF")
    csv = client.get(
        f"/camera/reports/{camera_session['session_id']}/download.csv"
    )
    assert csv.status_code == 200
    with sqlite3.connect(db_path) as connection:
        saved_reports = connection.execute(
            """
            SELECT report_format, report_blob
            FROM stored_reports
            WHERE session_id = ?
            ORDER BY report_format
            """,
            (camera_session["session_id"],),
        ).fetchall()
    assert saved_reports == [
        ("csv", csv.data),
        ("pdf", pdf.data),
    ]
    assert client.get("/camera/reports/not-a-real-session/download.pdf").status_code == 404


def test_reports_page_shows_empty_camera_report_state(camera_client):
    client, _db_path, _proof_folder = camera_client

    response = client.get("/reports")

    assert response.status_code == 200
    assert b"No camera reports yet" in response.data
    assert b"Download PDF" not in response.data


def test_pdf_generation_failure_returns_logged_service_error(
    camera_client,
    monkeypatch,
    caplog,
):
    client, db_path, _proof_folder = camera_client
    camera_session = create_camera_session("report-test-user", db_path)
    finish_camera_session(camera_session["session_id"], db_path=db_path)

    from reportlab import platypus

    def fail_build(*_args, **_kwargs):
        raise OSError("test PDF output failure")

    monkeypatch.setattr(platypus.SimpleDocTemplate, "build", fail_build)
    response = client.get(
        f"/camera/reports/{camera_session['session_id']}/download.pdf"
    )

    assert response.status_code == 503
    assert b"camera report PDF could not be generated" in response.data
    assert "test PDF output failure" in caplog.text


def test_starting_camera_clears_previous_session_error(camera_client, monkeypatch):
    client, _db_path, _proof_folder = camera_client
    monkeypatch.setattr(detector, "camera_state", "error")
    monkeypatch.setattr(detector, "camera_error", "previous session failed")

    started = client.post("/camera/start")
    counts = client.get("/counts")

    assert started.status_code == 200
    assert counts.json["status"] == "starting"
    assert counts.json["error"] is None


def test_browser_camera_frame_report_and_pdf_end_to_end(camera_client, monkeypatch):
    client, db_path, _proof_folder = camera_client
    _mock_yolo_model(monkeypatch)

    started = client.post("/camera/start")
    assert started.status_code == 200
    session_id = started.json["session_id"]
    assert client.get("/counts").json["status"] == "starting"
    active_reports = client.get("/reports")
    assert started.json["public_report_id"].encode() in active_reports.data
    assert b"Session in progress" in active_reports.data
    assert b"Download PDF" not in active_reports.data

    frame = client.post(
        f"/camera/sessions/{session_id}/frame",
        data=_jpeg_frame(),
        content_type="image/jpeg",
    )
    assert frame.status_code == 200
    assert frame.json["objects"] == {"person": 1}
    assert frame.json["total"] == 1
    assert frame.json["detections"][0]["bbox"] == [5, 7, 28, 43]
    assert client.get("/counts").json["status"] == "running"

    stopped = client.post("/stop_camera", json={"session_id": session_id})
    assert stopped.status_code == 200
    assert stopped.json["status"] == "completed"
    assert stopped.json["report_url"] == f"/camera/reports/{session_id}"
    report_page = client.get(stopped.json["report_url"], follow_redirects=True)
    assert report_page.status_code == 200
    assert session_id.encode() in report_page.data
    assert b"Download PDF" in report_page.data
    assert client.get("/counts").json["status"] == "idle"

    saved = get_camera_session(session_id, "report-test-user", db_path)
    assert saved["status"] == "completed"
    assert saved["total_unique_objects"] == 1
    assert saved["total_detection_events"] >= 1

    reports_page = client.get("/reports")
    assert reports_page.status_code == 200
    assert saved["public_report_id"].encode() in reports_page.data
    pdf = client.get(f"/camera/reports/{session_id}/download.pdf")
    assert pdf.status_code == 200
    assert pdf.mimetype == "application/pdf"
    assert pdf.data.startswith(b"%PDF")
    assert saved["public_report_id"].encode() in pdf.data
    assert format_ist_timestamp(saved["started_at"]).encode() in pdf.data
    assert b"Person" in pdf.data


def test_browser_camera_rejects_bad_frames_and_oversized_uploads(camera_client):
    client, _db_path, _proof_folder = camera_client
    started = client.post("/camera/start")
    session_id = started.json["session_id"]
    frame_url = f"/camera/sessions/{session_id}/frame"

    wrong_type = client.post(frame_url, data=b"not an image", content_type="text/plain")
    assert wrong_type.status_code == 415
    invalid_jpeg = client.post(
        frame_url,
        data=b"not a jpeg",
        content_type="image/jpeg",
    )
    assert invalid_jpeg.status_code == 400
    oversized = client.post(
        frame_url,
        data=b"x" * (client.application.config["CAMERA_FRAME_MAX_BYTES"] + 1),
        content_type="image/jpeg",
    )
    assert oversized.status_code == 413

    stopped = client.post("/stop_camera", json={"session_id": session_id})
    assert stopped.status_code == 200
    assert stopped.json["status"] == "error"
    assert stopped.json["warning"] == "No camera frames were processed."


def test_browser_camera_enforces_configured_frame_rate(camera_client, monkeypatch):
    client, _db_path, _proof_folder = camera_client
    _mock_yolo_model(monkeypatch)
    monkeypatch.setitem(
        client.application.config,
        "CAMERA_FRAME_INTERVAL_SECONDS",
        60.0,
    )
    started = client.post("/camera/start")
    frame_url = f"/camera/sessions/{started.json['session_id']}/frame"
    first = client.post(
        frame_url,
        data=_jpeg_frame(),
        content_type="image/jpeg",
    )
    second = client.post(
        frame_url,
        data=_jpeg_frame(),
        content_type="image/jpeg",
    )

    assert first.status_code == 200
    assert second.status_code == 429
    assert second.headers["Retry-After"] == "60"
    assert client.post(
        "/stop_camera",
        json={"session_id": started.json["session_id"]},
    ).status_code == 200


def test_browser_camera_surfaces_yolo_inference_failure(camera_client, monkeypatch):
    client, db_path, _proof_folder = camera_client

    class BrokenModel:
        def predict(self, **_kwargs):
            raise RuntimeError("mock YOLO failure")

    monkeypatch.setattr(detector, "_get_model", lambda: BrokenModel())
    started = client.post("/camera/start")
    session_id = started.json["session_id"]
    response = client.post(
        f"/camera/sessions/{session_id}/frame",
        data=_jpeg_frame(),
        content_type="image/jpeg",
    )

    assert response.status_code == 503
    assert "mock YOLO failure" in response.json["error"]
    status = client.get("/counts")
    assert status.json["status"] == "error"
    assert "mock YOLO failure" in status.json["error"]
    stopped = client.post("/stop_camera", json={"session_id": session_id})
    assert stopped.status_code == 200
    assert stopped.json["status"] == "error"
    assert get_camera_session(session_id, "report-test-user", db_path)["status"] == "error"


def test_browser_camera_frame_route_is_owner_scoped(camera_client, monkeypatch):
    client, db_path, _proof_folder = camera_client
    _mock_yolo_model(monkeypatch)
    owner_session = client.post("/camera/start").json
    owner_frame_url = f"/camera/sessions/{owner_session['session_id']}/frame"
    assert client.get("/counts").json["session_id"] == owner_session["session_id"]

    with client.session_transaction() as browser_session:
        browser_session["user"] = {
            "uid": "other-user",
            "user_id": "other-user",
            "firebase_authenticated": True,
        }
    assert client.get("/counts").json["session_id"] is None
    assert client.post(
        owner_frame_url,
        data=_jpeg_frame(),
        content_type="image/jpeg",
    ).status_code == 404
    second_session = client.post("/camera/start")
    assert second_session.status_code == 200
    assert second_session.json["session_id"] != owner_session["session_id"]

    with client.session_transaction() as browser_session:
        browser_session["user"] = {
            "uid": "report-test-user",
            "user_id": "report-test-user",
            "firebase_authenticated": True,
        }
    stopped = client.post(
        "/stop_camera",
        json={"session_id": owner_session["session_id"]},
    )
    assert stopped.status_code == 200
    assert stopped.json["status"] == "error"
    assert get_camera_session(
        second_session.json["session_id"],
        "other-user",
        db_path,
    )["status"] == "running"


def test_public_report_ids_migrate_stay_stable_and_are_not_reused(tmp_path):
    db_path = str(tmp_path / "legacy-report-id.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE camera_sessions(
            session_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            status TEXT NOT NULL,
            total_detection_events INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO camera_sessions(session_id, user_id, started_at, status)
        VALUES ('legacy-session', 'owner', '2025-01-02T03:04:05+00:00', 'completed');
        """
    )
    conn.commit()
    conn.close()

    init_db(db_path)
    first = get_camera_session("legacy-session", "owner", db_path)
    second = create_camera_session("owner", db_path)
    assert first["public_report_id"] == "REPORT-001"
    assert second["public_report_id"] == "REPORT-002"

    assert delete_camera_session("legacy-session", "owner", db_path)[0]
    third = create_camera_session("owner", db_path)
    assert third["public_report_id"] == "REPORT-003"
    init_db(db_path)
    assert get_camera_session(
        second["session_id"], "owner", db_path
    )["public_report_id"] == "REPORT-002"


def test_ist_formatter_converts_utc_once_and_duration_uses_elapsed_time():
    assert format_ist_timestamp("2026-10-15T04:03:29+00:00") == (
        "15-10-2026 09:33:29 AM IST"
    )
    assert format_ist_timestamp("2026-10-15T09:33:29") == (
        "15-10-2026 03:03:29 PM IST"
    )
    assert flask_app._session_duration(
        "2026-10-15T04:03:29+00:00",
        "2026-10-15T04:04:30+00:00",
    ) == "1m 1s"


def test_empty_report_csv_has_aligned_totals_and_proof_columns(camera_client):
    client, db_path, _proof_folder = camera_client
    camera_session = create_camera_session("report-test-user", db_path)
    finish_camera_session(camera_session["session_id"], db_path=db_path)

    response = client.get(
        f"/camera/reports/{camera_session['session_id']}/download.csv"
    )
    assert response.status_code == 200
    rows = list(csv.reader(io.StringIO(response.data.decode("utf-8-sig"))))
    assert len(rows[0]) == len(rows[1]) == 16
    assert rows[1][0] == "REPORT-001"
    assert rows[1][11:14] == ["0", "0", "0"]


def test_stop_finalizes_session_and_report_survives_refresh_and_recovery(
    camera_client,
    monkeypatch,
):
    client, db_path, _proof_folder = camera_client
    _mock_yolo_model(monkeypatch)
    started = client.post("/camera/start")
    assert started.status_code == 200
    session_id = started.json["session_id"]
    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE camera_sessions SET started_at = ? WHERE session_id = ?",
        ("2026-10-15T04:00:00+00:00", session_id),
    )
    conn.commit()
    conn.close()
    response = client.post(
        f"/camera/sessions/{session_id}/frame",
        data=_jpeg_frame(),
        content_type="image/jpeg",
    )
    assert response.status_code == 200

    response = client.post(
        "/stop_camera",
        json={"session_id": session_id},
    )
    assert response.status_code == 200
    assert response.json["success"] is True
    assert response.json["status"] == "completed"
    assert get_camera_session(
        session_id, "report-test-user", db_path
    )["status"] == "completed"

    recover_running_camera_sessions(db_path)
    page = client.get("/camera?start_date=&end_date=")
    assert page.status_code == 200
    assert b"REPORT-001" in page.data
    assert b"1 sessions" in page.data
    assert b"No camera reports match these filters" not in page.data
    dated_page = client.get(
        "/camera?start_date=2026-10-15&end_date=2026-10-15"
    )
    assert dated_page.status_code == 200
    assert b"REPORT-001" in dated_page.data
    repeated_stop = client.post(
        "/stop_camera",
        json={"session_id": session_id},
    )
    assert repeated_stop.status_code == 200
    assert repeated_stop.json["status"] == "completed"


def test_stop_waits_for_pending_browser_camera_persistence_and_can_retry(
    camera_client,
    monkeypatch,
):
    client, db_path, _proof_folder = camera_client
    _mock_yolo_model(monkeypatch)
    started = client.post("/camera/start")
    session_id = started.json["session_id"]
    frame_response = client.post(
        f"/camera/sessions/{session_id}/frame",
        data=_jpeg_frame(),
        content_type="image/jpeg",
    )
    assert frame_response.status_code == 200
    with flask_app.camera_session_lock:
        state = flask_app.browser_camera_sessions[session_id]
    original_flush = state.persister.flush

    def fail_flush():
        raise RuntimeError("persistence worker is still flushing")

    monkeypatch.setattr(state.persister, "flush", fail_flush)
    response = client.post("/stop_camera", json={"session_id": session_id})
    assert response.status_code == 503
    assert "persistence worker is still flushing" in response.json["error"]
    assert get_camera_session(session_id, "report-test-user", db_path)["status"] == "running"

    monkeypatch.setattr(state.persister, "flush", original_flush)
    retried = client.post("/stop_camera", json={"session_id": session_id})
    assert retried.status_code == 200
    assert retried.json["success"] is True
    assert retried.json["status"] == "completed"


def test_proof_persistence_is_async_and_uses_a_bounded_queue(
    camera_client,
    monkeypatch,
):
    _client, db_path, proof_folder = camera_client
    camera_session = create_camera_session("report-test-user", db_path)
    persister = flask_app._camera_detection_callback(camera_session["session_id"])
    encoding_started = threading.Event()
    allow_encoding = threading.Event()
    callback_done = threading.Event()
    callback_errors = []
    original_imencode = flask_app.cv2.imencode

    def delayed_imencode(*args, **kwargs):
        encoding_started.set()
        if not allow_encoding.wait(2):
            raise RuntimeError("Timed out waiting to finish test image encoding.")
        return original_imencode(*args, **kwargs)

    monkeypatch.setattr(flask_app.cv2, "imencode", delayed_imencode)
    frame = np.zeros((48, 64, 3), dtype=np.uint8)
    detection = {
        "class_name": "person",
        "class_id": 0,
        "confidence": 0.9,
        "bbox": [2, 3, 20, 24],
        "tracking_id": "track-1",
    }

    def enqueue_first_frame():
        try:
            persister(frame, [detection], "2026-10-15T04:00:00+00:00")
        except Exception as error:
            callback_errors.append(error)
        finally:
            callback_done.set()

    sender = threading.Thread(target=enqueue_first_frame)
    sender.start()
    try:
        assert encoding_started.wait(1)
        assert callback_done.wait(0.5)
        assert persister.jobs.maxsize == 8
        for _ in range(persister.jobs.maxsize):
            persister(frame, [detection], "2026-10-15T04:00:00.400+00:00")
        with pytest.raises(RuntimeError, match="falling behind"):
            persister(frame, [detection], "2026-10-15T04:00:00.400+00:00")
        assert persister.metrics["queue_full_errors"] == 1
    finally:
        allow_encoding.set()
        sender.join(timeout=2)
        persister.flush()

    assert not callback_errors
    assert not sender.is_alive()
    assert not persister.worker.is_alive()
    assert get_session_counts(camera_session["session_id"], db_path) == [{
        "class_name": "person",
        "unique_count": 1,
        "tracked_count": 1,
        "fallback_count": 0,
        "raw_event_count": 9,
        "unique_person_estimate": 1,
        "tracker_id_count": 1,
        "detection_observations": 9,
    }]
    conn = sqlite3.connect(db_path)
    proofs = conn.execute(
        "SELECT image_path, stored_image_id FROM detection_proofs WHERE session_id = ?",
        (camera_session["session_id"],),
    ).fetchall()
    stored_image = conn.execute(
        """
        SELECT image_blob, image_category, report_id
        FROM stored_images WHERE report_id = ?
        """,
        (camera_session["session_id"],),
    ).fetchone()
    conn.close()
    assert len(proofs) == 1
    assert proofs[0][0] == f"sqlite:{proofs[0][1]}"
    assert stored_image is not None
    assert stored_image[1:] == ("camera_proof", camera_session["session_id"])
    decoded_proof = cv2.imdecode(
        np.frombuffer(stored_image[0], dtype=np.uint8),
        cv2.IMREAD_COLOR,
    )
    assert decoded_proof is not None


def test_database_recovery_keeps_records_and_marks_running_sessions_interrupted(
    tmp_path,
):
    db_path = str(tmp_path / "restart.db")
    init_db(db_path)
    recover_running_camera_sessions(db_path)
    camera_session = create_camera_session("owner", db_path)
    record_detection_events(
        camera_session["session_id"],
        [{
            "class_name": "bicycle",
            "confidence": 0.88,
            "bbox": [1, 2, 3, 4],
            "tracking_id": "bike-1",
        }],
        db_path,
    )

    recover_running_camera_sessions(db_path)

    recovered = get_camera_session(camera_session["session_id"], "owner", db_path)
    assert recovered["status"] == "interrupted"
    assert recovered["ended_at"]
    assert recovered["total_unique_objects"] == 1
    assert recovered["total_detection_events"] == 1
    assert create_camera_session("owner", db_path)["status"] == "running"

    conn = sqlite3.connect(db_path)
    foreign_keys = conn.execute("PRAGMA foreign_key_list(detection_records)").fetchall()
    conn.close()
    assert any(row[2] == "camera_sessions" and row[6].upper() == "CASCADE" for row in foreign_keys)


def test_sqlite_allows_independent_active_camera_sessions_per_user(tmp_path):
    db_path = str(tmp_path / "per-user-camera-sessions.db")
    init_db(db_path)
    recover_running_camera_sessions(db_path)

    owner_session = create_camera_session("owner-a", db_path)
    second_user_session = create_camera_session("owner-b", db_path)
    with pytest.raises(sqlite3.IntegrityError):
        create_camera_session("owner-a", db_path)

    assert owner_session["status"] == "running"
    assert second_user_session["status"] == "running"


def test_existing_camera_database_migrates_retention_timestamps(tmp_path):
    db_path = str(tmp_path / "pre-retention.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE camera_sessions(
            session_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            status TEXT NOT NULL,
            total_detection_events INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE detection_proofs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL REFERENCES camera_sessions(session_id)
                ON DELETE CASCADE,
            image_path TEXT NOT NULL UNIQUE,
            captured_at TEXT NOT NULL,
            labels_json TEXT NOT NULL
        );
        INSERT INTO camera_sessions(session_id, user_id, started_at, status)
        VALUES ('legacy-session', 'owner', '2025-01-02T03:04:05+00:00', 'completed');
        INSERT INTO detection_proofs(session_id, image_path, captured_at, labels_json)
        VALUES (
            'legacy-session',
            'camera_proofs/legacy-session/proof.jpg',
            '2025-01-02T03:05:06+00:00',
            '{}'
        );
        """
    )
    conn.commit()
    conn.close()

    init_db(db_path)

    conn = sqlite3.connect(db_path)
    migrated = conn.execute(
        """
        SELECT s.created_at, p.created_at
        FROM camera_sessions s JOIN detection_proofs p ON p.session_id = s.session_id
        WHERE s.session_id = 'legacy-session'
        """
    ).fetchone()
    conn.close()
    assert migrated == (
        "2025-01-02T03:04:05+00:00",
        "2025-01-02T03:05:06+00:00",
    )


def test_retention_cleanup_removes_only_expired_sessions_and_proofs(tmp_path):
    db_path = str(tmp_path / "retention.db")
    proof_root = tmp_path / "camera_proofs"
    init_db(db_path)
    unrelated_files = [
        tmp_path / "static" / "uploads" / "images" / "source.jpg",
        tmp_path / "static" / "uploads" / "videos" / "source.mp4",
        tmp_path / "models" / "yolo11l.pt",
    ]
    for path in unrelated_files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"unrelated source")
        os.utime(path, (1, 1))

    expired = create_camera_session("owner", db_path)
    expired_path = proof_root / expired["session_id"] / "expired.jpg"
    expired_path.parent.mkdir(parents=True)
    expired_path.write_bytes(b"expired proof")
    save_detection_proof(
        expired["session_id"],
        f"camera_proofs/{expired['session_id']}/expired.jpg",
        Counter({"person": 1}),
        [{
            "class_name": "person",
            "confidence": 0.9,
            "bbox": [1, 2, 3, 4],
            "tracking_id": "1",
        }],
        db_path,
    )
    finish_camera_session(expired["session_id"], db_path=db_path)

    retained = create_camera_session("owner", db_path)
    retained_path = proof_root / retained["session_id"] / "retained.jpg"
    retained_path.parent.mkdir(parents=True)
    retained_path.write_bytes(b"retained proof")
    orphan_path = proof_root / "orphan-session" / "orphan.jpg"
    orphan_path.parent.mkdir(parents=True)
    orphan_path.write_bytes(b"orphan proof")
    old_orphan_path = proof_root / "old-orphan-session" / "old.jpg"
    old_orphan_path.parent.mkdir(parents=True)
    old_orphan_path.write_bytes(b"old orphan proof")
    os.utime(old_orphan_path, (1, 1))
    save_detection_proof(
        retained["session_id"],
        f"camera_proofs/{retained['session_id']}/retained.jpg",
        Counter({"car": 1}),
        [{
            "class_name": "car",
            "confidence": 0.8,
            "bbox": [1, 2, 3, 4],
            "tracking_id": "2",
        }],
        db_path,
    )
    finish_camera_session(retained["session_id"], db_path=db_path)

    active = create_camera_session("owner", db_path)
    active_path = proof_root / active["session_id"] / "active.jpg"
    active_path.parent.mkdir(parents=True)
    active_path.write_bytes(b"active proof")
    save_detection_proof(
        active["session_id"],
        f"camera_proofs/{active['session_id']}/active.jpg",
        Counter({"person": 1}),
        [{
            "class_name": "person",
            "confidence": 0.9,
            "bbox": [1, 2, 3, 4],
            "tracking_id": "3",
        }],
        db_path,
    )

    conn = sqlite3.connect(db_path)
    conn.execute(
        "UPDATE camera_sessions SET created_at = '2020-01-01T00:00:00+00:00' WHERE session_id = ?",
        (expired["session_id"],),
    )
    conn.execute(
        "UPDATE detection_proofs SET created_at = '2020-01-01T00:00:00+00:00' WHERE session_id = ?",
        (expired["session_id"],),
    )
    conn.execute(
        "UPDATE detection_proofs SET created_at = '2020-01-01T00:00:00+00:00' WHERE session_id = ?",
        (active["session_id"],),
    )
    conn.commit()
    conn.close()

    results = cleanup_expired_camera_data(proof_root, db_path, retention_days=30)

    assert results["sessions"] == 1
    assert results["proof_records"] == 1
    assert get_camera_session(expired["session_id"], "owner", db_path) is None
    assert get_camera_session(retained["session_id"], "owner", db_path) is not None
    assert get_camera_session(active["session_id"], "owner", db_path)["status"] == "running"
    assert not expired_path.exists()
    assert retained_path.is_file()
    assert active_path.is_file()
    assert orphan_path.is_file()
    assert not old_orphan_path.exists()
    assert Path(db_path).is_file()
    assert all(path.is_file() for path in unrelated_files)


def test_camera_workflow_persists_reports_images_downloads_and_scoped_deletion(
    camera_client,
    monkeypatch,
):
    client, db_path, proof_folder = camera_client
    frame = np.zeros((48, 64, 3), dtype=np.uint8)

    class Box:
        def __init__(self, class_id, confidence, coordinates):
            self.cls = np.array([class_id])
            self.conf = np.array([confidence])
            self.xyxy = np.array([coordinates], dtype=np.float32)

    class Result:
        names = {0: "person", 1: "car"}
        boxes = [
            Box(0, 0.91, [5, 7, 28, 43]),
            Box(1, 0.86, [30, 10, 60, 40]),
        ]

    class Model:
        def predict(self, **_kwargs):
            return [Result()]

    monkeypatch.setattr(detector, "_get_model", lambda: Model())
    monkeypatch.setattr(
        flask_app,
        "get_live_status",
        lambda: {"model_loaded": True},
    )

    camera_page = client.get("/camera")
    assert camera_page.status_code == 200
    assert b"camera/start" in camera_page.data
    camera_script = (
        Path(__file__).resolve().parents[1] / "static" / "js" / "camera.js"
    ).read_text(encoding="utf-8")
    assert "navigator.mediaDevices.getUserMedia" in camera_script

    started = client.post("/camera/start")
    assert started.status_code == 200
    first_session_id = started.json["session_id"]
    duplicate = client.post("/camera/start")
    assert duplicate.status_code == 409

    frame_response = client.post(
        f"/camera/sessions/{first_session_id}/frame",
        data=_jpeg_frame(),
        content_type="image/jpeg",
    )
    assert frame_response.status_code == 200
    assert frame_response.json["objects"] == {"person": 1, "car": 1}
    assert frame_response.json["total"] == 2
    assert client.get("/video_feed").status_code == 410

    with client.session_transaction() as browser_session:
        browser_session["user"] = {
            "uid": "different-user",
            "user_id": "different-user",
            "firebase_authenticated": True,
        }
    assert client.post(
        f"/camera/sessions/{first_session_id}/frame",
        data=_jpeg_frame(),
        content_type="image/jpeg",
    ).status_code == 404
    second_started = client.post("/camera/start")
    assert second_started.status_code == 200
    second_session_id = second_started.json["session_id"]
    assert second_session_id != first_session_id
    second_frame = client.post(
        f"/camera/sessions/{second_session_id}/frame",
        data=_jpeg_frame(),
        content_type="image/jpeg",
    )
    assert second_frame.status_code == 200

    with client.session_transaction() as browser_session:
        browser_session["user"] = {
            "uid": "report-test-user",
            "user_id": "report-test-user",
            "firebase_authenticated": True,
        }
    first_stopped = client.post(
        "/stop_camera",
        json={"session_id": first_session_id},
    )
    assert first_stopped.status_code == 200
    assert first_stopped.json["status"] == "completed"
    first_report = get_camera_session(first_session_id, "report-test-user", db_path)
    assert first_report["total_unique_objects"] == 2
    assert first_report["total_detection_events"] == 2

    reports_page = client.get("/camera")
    assert reports_page.status_code == 200
    assert first_session_id.encode() in reports_page.data
    assert b"person" in reports_page.data
    detail_page = client.get(f"/camera/reports/{first_session_id}")
    assert detail_page.status_code == 302
    assert "/camera?session_id=" in detail_page.headers["Location"]

    csv_response = client.get(f"/camera/reports/{first_session_id}/download.csv")
    assert csv_response.status_code == 200
    assert b"unique_tracker_ids" in csv_response.data
    assert b"person" in csv_response.data
    assert b"REPORT-001" in csv_response.data
    assert b"IST" in csv_response.data
    csv_rows = list(csv.reader(io.StringIO(csv_response.data.decode("utf-8-sig"))))
    assert len(csv_rows[0]) == len(csv_rows[1])
    assert csv_rows[1][11:14] == ["2", "2", "1"]
    pdf_response = client.get(f"/camera/reports/{first_session_id}/download.pdf")
    assert pdf_response.status_code == 200
    assert pdf_response.data.startswith(b"%PDF")

    gallery = client.get("/camera/proofs")
    assert gallery.status_code == 302
    assert first_session_id.encode() in client.get("/camera").data
    assert b"91.0%" in client.get("/camera").data
    conn = sqlite3.connect(db_path)
    proof_rows = conn.execute(
        "SELECT id, image_path, stored_image_id FROM detection_proofs WHERE session_id = ?",
        (first_session_id,),
    ).fetchall()
    conn.close()
    assert len(proof_rows) == 1
    proof_id, image_path, stored_image_id = proof_rows[0]
    assert image_path == f"sqlite:{stored_image_id}"
    assert stored_image_id
    with sqlite3.connect(db_path) as conn:
        stored_proof = conn.execute(
            """
            SELECT image_blob, image_category, report_id, user_id
            FROM stored_images WHERE image_id = ?
            """,
            (stored_image_id,),
        ).fetchone()
    assert stored_proof is not None
    assert stored_proof[1:] == (
        "camera_proof",
        first_session_id,
        "report-test-user",
    )
    report_images = ImageStorageService(db_path).get_report_images(
        "report-test-user",
        first_session_id,
    )
    assert [item["image_id"] for item in report_images] == [stored_image_id]
    assert not ImageStorageService(db_path).delete_image(
        stored_image_id,
        "report-test-user",
    )
    assert not (Path(proof_folder).parent / image_path).exists()
    assert client.get(f"/static/{image_path}").status_code == 404

    image_response = client.get(f"/camera/proofs/{proof_id}/view")
    assert image_response.status_code == 200
    assert image_response.data == stored_proof[0]
    decoded = cv2.imdecode(
        np.frombuffer(image_response.data, dtype=np.uint8),
        cv2.IMREAD_COLOR,
    )
    assert decoded is not None and decoded.shape == frame.shape
    image_response.close()
    image_download = client.get(f"/camera/proofs/{proof_id}/download")
    assert image_download.status_code == 200
    assert image_download.headers["Content-Disposition"].startswith("attachment;")
    image_download.close()

    with client.session_transaction() as browser_session:
        browser_session["user"] = {
            "uid": "different-user",
            "user_id": "different-user",
            "firebase_authenticated": True,
        }
    assert client.get(f"/camera/reports/{first_session_id}").status_code == 404
    assert client.get(f"/camera/proofs/{proof_id}/view").status_code == 404

    second_stopped = client.post(
        "/stop_camera",
        json={"session_id": second_session_id},
    )
    assert second_stopped.status_code == 200
    assert second_stopped.json["status"] == "completed"
    assert get_camera_session(
        second_session_id,
        "different-user",
        db_path,
    )["status"] == "completed"
    conn = sqlite3.connect(db_path)
    second_proof = conn.execute(
        "SELECT image_path, stored_image_id FROM detection_proofs WHERE session_id = ?",
        (second_session_id,),
    ).fetchone()
    conn.close()
    assert second_proof is not None
    assert second_proof[0] == f"sqlite:{second_proof[1]}"
    assert client.post("/logout").status_code == 302
    assert client.get("/camera").status_code == 302
    with client.session_transaction() as browser_session:
        browser_session["user"] = {
            "uid": "report-test-user",
            "user_id": "report-test-user",
            "firebase_authenticated": True,
        }
    owner_reports = client.get("/camera").data
    assert first_session_id.encode() in owner_reports
    assert second_session_id.encode() not in owner_reports

    deleted = client.post(f"/camera/reports/{first_session_id}/delete")
    assert deleted.status_code == 302
    assert get_camera_session(first_session_id, "report-test-user", db_path) is None
    assert get_camera_session(second_session_id, "different-user", db_path) is not None
    with sqlite3.connect(db_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM stored_images WHERE report_id = ?",
            (first_session_id,),
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM stored_images WHERE report_id = ?",
            (second_session_id,),
        ).fetchone()[0] == 1

    conn = sqlite3.connect(db_path)
    remaining_records = conn.execute(
        "SELECT COUNT(*) FROM detection_records WHERE session_id = ?",
        (first_session_id,),
    ).fetchone()[0]
    remaining_proofs = conn.execute(
        "SELECT COUNT(*) FROM detection_proofs WHERE session_id = ?",
        (first_session_id,),
    ).fetchone()[0]
    remaining_images = conn.execute(
        "SELECT COUNT(*) FROM stored_images WHERE report_id = ?",
        (first_session_id,),
    ).fetchone()[0]
    conn.close()
    assert remaining_records == 0
    assert remaining_proofs == 0
    assert remaining_images == 0
