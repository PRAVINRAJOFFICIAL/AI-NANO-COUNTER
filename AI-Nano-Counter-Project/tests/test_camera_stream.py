import logging
import threading
import time
from pathlib import Path

import numpy as np
import pytest

import app as flask_app
import ai.detector as detector


class FakeCamera:
    def __init__(self, opened=True, read_success=True):
        self.opened = opened
        self.read_success = read_success
        self.released = False

    def isOpened(self):
        return self.opened and not self.released

    def read(self):
        return self.read_success and self.isOpened(), np.zeros((48, 64, 3), dtype=np.uint8)

    def set(self, *_args):
        return True

    def release(self):
        self.released = True


class ThrottledFakeCamera(FakeCamera):
    def read(self):
        time.sleep(0.002)
        return super().read()


class FakeBox:
    cls = [0]
    conf = [0.92]
    xyxy = np.array([[2, 3, 20, 24]], dtype=np.float32)
    id = None


class FakeResult:
    names = {0: "person"}
    boxes = [FakeBox()]

    def plot(self):
        return np.zeros((48, 64, 3), dtype=np.uint8)


class FakeModel:
    def predict(self, **_kwargs):
        return [FakeResult()]


class FakePhoneBox:
    cls = [67]
    conf = [0.91]
    xyxy = np.array([[4, 5, 24, 35]], dtype=np.float32)
    id = None


class FakePhoneResult:
    names = {67: "Cell Phone"}
    boxes = [FakePhoneBox()]

    def plot(self):
        return np.zeros((48, 64, 3), dtype=np.uint8)


class FakePhoneModel:
    def predict(self, **_kwargs):
        return [FakePhoneResult()]


def reset_detector(monkeypatch):
    monkeypatch.setattr(detector, "camera", None)
    monkeypatch.setattr(detector, "live_counts", {})
    monkeypatch.setattr(detector, "camera_state", "idle")
    monkeypatch.setattr(detector, "camera_fps", 0.0)
    monkeypatch.setattr(detector, "camera_error", None)
    monkeypatch.setattr(detector, "latest_display_detections", [])
    monkeypatch.setattr(detector, "camera_display_fps", 0.0)
    monkeypatch.setattr(detector, "inference_interval_seconds", 0.2)
    monkeypatch.setattr(detector, "inference_image_size", 640)
    monkeypatch.setattr(detector, "display_interval_seconds", 0.1)


def test_generate_frames_emits_jpeg_counts_and_releases_camera(monkeypatch):
    reset_detector(monkeypatch)
    camera = FakeCamera()
    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: FakeModel())

    active_camera, first_frame = detector.prepare_camera_stream()
    stream = detector.generate_frames(active_camera, first_frame)
    try:
        part = next(stream)
        header, payload = part.split(b"\r\n\r\n", 1)
        jpeg = payload.rstrip(b"\r\n")

        assert header.startswith(b"--frame\r\nContent-Type: image/jpeg")
        assert jpeg.startswith(b"\xff\xd8")
        assert jpeg.endswith(b"\xff\xd9")
        deadline = time.monotonic() + 1
        while not detector.get_live_counts() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert detector.get_live_counts() == {"person": 1}
        assert detector.get_live_status()["running"] is True
        assert detector.get_live_status()["fps"] > 0
    finally:
        stream.close()

    assert camera.released is True
    assert detector.get_live_status()["status"] == "idle"


def test_live_inference_failure_is_reported_and_logged(monkeypatch, caplog):
    reset_detector(monkeypatch)
    camera = ThrottledFakeCamera()

    class FailingModel:
        def predict(self, **_kwargs):
            raise RuntimeError("test inference failure")

    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: FailingModel())
    caplog.set_level(logging.ERROR, logger="ai.detector")

    active_camera, first_frame = detector.prepare_camera_stream()
    stream = detector.generate_frames(active_camera, first_frame)
    try:
        next(stream)
        deadline = time.monotonic() + 1
        while (
            detector.get_live_status()["status"] != "error"
            and time.monotonic() < deadline
        ):
            time.sleep(0.005)
        status = detector.get_live_status()
        assert status["status"] == "error"
        assert status["error"] == "test inference failure"
        assert "Live camera YOLO inference failed" in caplog.text
        assert "test inference failure" in caplog.text
    finally:
        stream.close()

    assert camera.released


def test_cell_phone_result_keeps_model_class_id_and_trackless_detection(monkeypatch):
    reset_detector(monkeypatch)
    camera = FakeCamera()
    observations = []
    callback_called = threading.Event()
    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: FakePhoneModel())

    def record_observations(_annotated, detections, _captured_at):
        observations.extend(detections)
        callback_called.set()

    active_camera, first_frame = detector.prepare_camera_stream()
    stream = detector.generate_frames(
        active_camera,
        first_frame,
        on_detection=record_observations,
    )
    try:
        next(stream)
        assert callback_called.wait(1)
        assert detector.get_live_counts() == {"cell phone": 1}
        assert observations == [{
            "class_name": "cell phone",
            "class_id": 67,
            "confidence": 0.91,
            "bbox": [4.0, 5.0, 24.0, 35.0],
            "tracking_id": None,
        }]
    finally:
        stream.close()


def test_latest_frame_stream_uses_one_worker_pair_and_stops_cleanly(monkeypatch):
    reset_detector(monkeypatch)
    camera = FakeCamera()
    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: FakeModel())

    active_camera, first_frame = detector.prepare_camera_stream()
    stream = detector.generate_frames(active_camera, first_frame)
    try:
        first_part = next(stream)
        assert first_part.startswith(b"--frame\r\n")
        capture_worker = detector.capture_thread
        inference_worker = detector.inference_thread
        assert capture_worker is not None and capture_worker.is_alive()
        assert inference_worker is not None and inference_worker.is_alive()

        duplicate_stream = detector.generate_frames(active_camera, first_frame)
        with pytest.raises(RuntimeError, match="already active"):
            next(duplicate_stream)
    finally:
        stream.close()

    assert camera.released
    assert detector.capture_thread is None
    assert detector.inference_thread is None
    assert not capture_worker.is_alive()
    assert not inference_worker.is_alive()
    stopped_status = detector.get_live_status()
    assert stopped_status["frame_queue_depth"] == 0
    assert stopped_status["inference_ms"] == 0


def test_latest_frame_metrics_report_skips_without_queue_growth(monkeypatch):
    reset_detector(monkeypatch)
    camera = ThrottledFakeCamera()
    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: SlowFakeModel())

    active_camera, first_frame = detector.prepare_camera_stream()
    stream = detector.generate_frames(active_camera, first_frame)
    try:
        next(stream)
        time.sleep(0.32)
        status = detector.get_live_status()
        assert status["inference_ms"] >= 10
        assert status["frame_age_ms"] >= status["inference_ms"]
        assert status["frame_queue_depth"] in {0, 1}
        assert status["dropped_frames"] > 0
    finally:
        stream.close()

    assert camera.released


def test_live_camera_javascript_uses_sequential_browser_camera_frames():
    project_root = Path(__file__).resolve().parents[1]
    template = (project_root / "templates" / "camera.html").read_text(encoding="utf-8")
    script = (project_root / "static" / "js" / "camera.js").read_text(encoding="utf-8")
    assert '<video id="videoFeed"' in template
    assert 'id="cameraSelect"' in template
    assert 'id="cameraFacing"' in template
    assert "navigator.mediaDevices.getUserMedia" in script
    assert "navigator.mediaDevices.enumerateDevices" in script
    assert "runFrameLoop" in script
    assert "await sendFrame(sessionId)" in script
    assert "track.stop()" in script
    assert "filename='js/camera.js', v='7'" in template
    assert "Receiving frames" in script
    assert "Inference active" in script


class SlowFakeModel:
    def predict(self, **_kwargs):
        time.sleep(0.02)
        return [FakeResult()]


def test_camera_tracking_uses_configured_bytetrack_resolution(monkeypatch):
    reset_detector(monkeypatch)
    camera = ThrottledFakeCamera()
    options = {}
    result_ready = threading.Event()

    class TrackModel:
        def track(self, **kwargs):
            options.update(kwargs)
            result_ready.set()
            return [FakeResult()]

    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: TrackModel())
    detector.configure_camera_stream(0.1, 78, 0.55, 960, 10)

    active_camera, first_frame = detector.prepare_camera_stream()
    stream = detector.generate_frames(active_camera, first_frame)
    try:
        next(stream)
        assert result_ready.wait(1)
        deadline = time.monotonic() + 1
        while not detector.get_live_counts() and time.monotonic() < deadline:
            time.sleep(0.005)
        assert options["persist"] is True
        assert options["tracker"] == "bytetrack.yaml"
        assert options["imgsz"] == 960
    finally:
        stream.close()

    assert camera.released


def test_camera_accepts_480_inference_size(monkeypatch):
    reset_detector(monkeypatch)
    detector.configure_camera_stream(0.2, 78, 0.55, 480, 10)
    assert detector.inference_image_size == 480


def test_live_preview_advances_between_inference_calls(monkeypatch):
    reset_detector(monkeypatch)
    camera = ThrottledFakeCamera()
    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: SlowFakeModel())
    detector.configure_camera_stream(0.5, 78, 0.55, 640, 20)

    active_camera, first_frame = detector.prepare_camera_stream()
    stream = detector.generate_frames(active_camera, first_frame)
    try:
        next(stream)
        time.sleep(0.3)
        status = detector.get_live_status()
        assert status["display_fps"] >= 5
        assert status["capture_fps"] > status["fps"]
    finally:
        stream.close()


def test_prepare_camera_stream_reports_unavailable_webcam(monkeypatch):
    reset_detector(monkeypatch)
    camera = FakeCamera(opened=False)
    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: FakeModel())

    with pytest.raises(RuntimeError, match="camera permission"):
        detector.prepare_camera_stream()

    assert camera.released is True
    assert detector.get_live_status()["status"] == "error"
    assert "Unable to open webcam" in detector.get_live_status()["error"]


def test_prepare_camera_stream_reports_failed_initial_frame(monkeypatch):
    reset_detector(monkeypatch)
    camera = FakeCamera(read_success=False)
    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: FakeModel())

    with pytest.raises(RuntimeError, match="did not return a frame"):
        detector.prepare_camera_stream()

    assert camera.released is True
    assert detector.get_live_status()["status"] == "error"


def test_missing_yolo_model_has_clear_error(monkeypatch, tmp_path):
    monkeypatch.setattr(detector, "model", None)
    monkeypatch.setattr(detector, "MODEL_PATH", tmp_path / "missing-yolo11l.pt")

    with pytest.raises(FileNotFoundError, match="Required YOLO11L model"):
        detector._get_model()


def test_legacy_video_feed_is_disabled_without_opening_server_camera(monkeypatch, tmp_path):
    db_path = str(tmp_path / "camera-stream-test.db")
    flask_app.init_db(db_path)
    flask_app.recover_running_camera_sessions(db_path)
    monkeypatch.setitem(flask_app.app.config, "DATABASE", db_path)
    camera_open_calls = []
    monkeypatch.setattr(
        detector.cv2,
        "VideoCapture",
        lambda *_args, **_kwargs: camera_open_calls.append(True),
    )

    client = flask_app.app.test_client()
    with client.session_transaction() as session:
        session["user"] = {
            "uid": "camera-test",
            "user_id": "camera-test",
            "firebase_authenticated": True,
        }

    response = client.get("/video_feed")
    assert response.status_code == 410
    assert "browser camera" in response.json["error"].lower()
    assert camera_open_calls == []


def test_counts_without_camera_session_reports_idle_not_error(monkeypatch, tmp_path):
    db_path = str(tmp_path / "camera-counts-idle-test.db")
    flask_app.init_db(db_path)
    flask_app.recover_running_camera_sessions(db_path)
    monkeypatch.setitem(flask_app.app.config, "DATABASE", db_path)
    monkeypatch.setattr(
        flask_app,
        "get_live_status",
        lambda: {
            "running": True,
            "status": "running",
            "error": None,
            "model_loaded": True,
        },
    )

    client = flask_app.app.test_client()
    with client.session_transaction() as browser_session:
        browser_session["user"] = {
            "uid": "camera-test",
            "user_id": "camera-test",
            "firebase_authenticated": True,
        }

    response = client.get("/counts")

    assert response.status_code == 200
    assert response.json["status"] == "idle"
    assert response.json["running"] is False
    assert response.json["error"] is None