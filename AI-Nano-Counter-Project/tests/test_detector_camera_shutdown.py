import threading
import time
import logging

import numpy as np
import pytest

import ai.detector as detector
from ai.detector import CameraShutdownIncompleteError


class BlockingCamera:
    def __init__(self):
        self.read_calls = 0
        self.read_entered = threading.Event()
        self.release_threads = []

    def isOpened(self):
        return True

    def read(self):
        self.read_calls += 1
        if self.read_calls == 1:
            return True, np.zeros((48, 64, 3), dtype=np.uint8)
        self.read_entered.set()
        detector.camera_stop_event.wait(timeout=2)
        return False, None

    def set(self, *_args):
        return True

    def release(self):
        self.release_threads.append(threading.current_thread().name)


class EmptyResult:
    names = {}
    boxes = []

    def plot(self):
        return np.zeros((48, 64, 3), dtype=np.uint8)


class EmptyModel:
    def predict(self, **_kwargs):
        return [EmptyResult()]


def test_capture_worker_releases_camera_after_stop_signal(monkeypatch):
    camera = BlockingCamera()
    monkeypatch.setattr(detector, "camera", None)
    monkeypatch.setattr(detector, "capture_thread", None)
    monkeypatch.setattr(detector, "inference_thread", None)
    monkeypatch.setattr(detector, "camera_state", "idle")
    monkeypatch.setattr(detector, "camera_error", None)
    monkeypatch.setattr(detector, "live_counts", {})
    monkeypatch.setattr(detector, "camera_on_detection", None)
    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: EmptyModel())

    active_camera, first_frame = detector.prepare_camera_stream()
    stream = detector.generate_frames(active_camera, first_frame)
    try:
        next(stream)
        assert camera.read_entered.wait(timeout=1)
    finally:
        stream.close()

    assert camera.release_threads == ["camera-frame-capture"]
    assert detector.capture_thread is None
    assert detector.inference_thread is None
    assert detector.get_live_status()["status"] == "idle"


def test_stop_waits_for_inflight_inference_before_releasing_state(monkeypatch):
    camera = BlockingCamera()
    inference_started = threading.Event()

    class SlowModel:
        def predict(self, **_kwargs):
            inference_started.set()
            time.sleep(0.1)
            return [EmptyResult()]

    monkeypatch.setattr(detector, "camera", None)
    monkeypatch.setattr(detector, "capture_thread", None)
    monkeypatch.setattr(detector, "inference_thread", None)
    monkeypatch.setattr(detector, "camera_state", "idle")
    monkeypatch.setattr(detector, "camera_error", None)
    monkeypatch.setattr(detector, "live_counts", {})
    monkeypatch.setattr(detector, "camera_on_detection", None)
    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: SlowModel())

    active_camera, first_frame = detector.prepare_camera_stream()
    stream = detector.generate_frames(active_camera, first_frame)
    try:
        next(stream)
        assert inference_started.wait(timeout=1)
        detector.release_camera()
    finally:
        stream.close()

    assert camera.release_threads == ["camera-frame-capture"]
    assert detector.capture_thread is None
    assert detector.inference_thread is None
    assert detector.get_live_status()["status"] == "idle"


def test_stop_interrupts_camera_worker_waiting_for_shared_model_lock(monkeypatch):
    class ContinuousCamera(BlockingCamera):
        def read(self):
            self.read_calls += 1
            time.sleep(0.002)
            return True, np.zeros((48, 64, 3), dtype=np.uint8)

    camera = ContinuousCamera()
    inference_started = threading.Event()
    inference_waiting_for_lock = threading.Event()

    class ObservedLock:
        def __init__(self):
            self.lock = threading.Lock()

        def acquire(self, timeout=-1):
            if threading.current_thread().name == "camera-yolo-inference":
                inference_waiting_for_lock.set()
            return self.lock.acquire(timeout=timeout)

        def release(self):
            self.lock.release()

        def locked(self):
            return self.lock.locked()

    class CountingModel:
        def predict(self, **_kwargs):
            inference_started.set()
            return [EmptyResult()]

    processing_lock = ObservedLock()
    assert processing_lock.acquire()
    monkeypatch.setattr(detector, "camera_processing_lock", processing_lock)
    monkeypatch.setattr(detector, "camera", None)
    monkeypatch.setattr(detector, "capture_thread", None)
    monkeypatch.setattr(detector, "inference_thread", None)
    monkeypatch.setattr(detector, "camera_state", "idle")
    monkeypatch.setattr(detector, "camera_error", None)
    monkeypatch.setattr(detector, "live_counts", {})
    monkeypatch.setattr(detector, "camera_on_detection", None)
    monkeypatch.setattr(detector.cv2, "VideoCapture", lambda _index: camera)
    monkeypatch.setattr(detector, "_get_model", lambda: CountingModel())

    active_camera, first_frame = detector.prepare_camera_stream()
    stream = detector.generate_frames(active_camera, first_frame)
    try:
        next(stream)
        assert inference_waiting_for_lock.wait(timeout=1)
        worker = detector.inference_thread
        assert worker is not None and worker.is_alive()

        started_at = time.perf_counter()
        detector.release_camera(active_camera)

        assert time.perf_counter() - started_at < 1
        assert not worker.is_alive()
        assert not inference_started.is_set()
        assert camera.release_threads == ["camera-frame-capture"]
        assert detector.get_live_status()["status"] == "idle"
    finally:
        if processing_lock.locked():
            processing_lock.release()
        stream.close()


def test_camera_release_failure_keeps_resource_for_retry(monkeypatch):
    class FailOnceCamera(BlockingCamera):
        def release(self):
            self.release_threads.append(threading.current_thread().name)
            if len(self.release_threads) == 1:
                raise RuntimeError("temporary device release failure")

    camera = FailOnceCamera()
    monkeypatch.setattr(detector, "camera", camera)
    monkeypatch.setattr(detector, "capture_thread", None)
    monkeypatch.setattr(detector, "inference_thread", None)
    monkeypatch.setattr(detector, "camera_state", "running")
    monkeypatch.setattr(detector, "camera_error", None)
    monkeypatch.setattr(detector, "camera_on_detection", None)

    with pytest.raises(CameraShutdownIncompleteError, match="camera release failed"):
        detector.release_camera()

    assert detector.camera is camera
    assert detector.get_live_status()["status"] == "error"

    assert detector.release_camera() is True
    assert camera.release_threads == ["MainThread", "MainThread"]
    assert detector.camera is None
    assert detector.get_live_status()["status"] == "idle"


def test_camera_shutdown_timeout_logs_blocked_worker_stack(monkeypatch, caplog):
    blocked = threading.Event()
    worker_started = threading.Event()

    def blocked_inference():
        worker_started.set()
        blocked.wait()

    worker = threading.Thread(
        target=blocked_inference,
        name="camera-yolo-inference",
        daemon=True,
    )
    worker.start()
    assert worker_started.wait(timeout=1)
    actual_join = worker.join
    monkeypatch.setattr(worker, "join", lambda timeout=None: None)
    monkeypatch.setattr(detector, "camera", None)
    monkeypatch.setattr(detector, "capture_thread", None)
    monkeypatch.setattr(detector, "inference_thread", worker)
    monkeypatch.setattr(detector, "camera_state", "running")
    monkeypatch.setattr(detector, "camera_error", None)
    monkeypatch.setattr(detector, "camera_on_detection", None)

    try:
        with caplog.at_level(logging.ERROR, logger="ai.detector"):
            with pytest.raises(
                CameraShutdownIncompleteError,
                match="camera worker camera-yolo-inference did not stop",
            ):
                detector.release_camera()
        assert "blocked_inference" in caplog.text
    finally:
        blocked.set()
        actual_join(timeout=1)