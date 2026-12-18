from flask import (
    abort,
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    jsonify,
    session,
    flash,
    send_file,
)
from werkzeug.utils import secure_filename
from werkzeug.middleware.proxy_fix import ProxyFix

from functools import wraps
from dataclasses import dataclass, field
from dotenv import load_dotenv

import csv
import io
import os
import math
import mimetypes
import queue
import re
import sqlite3
import threading
import time
from uuid import uuid4
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from firebase_auth import ensure_authenticated_role, verify_token
from models.database import (
    get_db_connection,
    get_or_create_profile_id,
    init_analytics_db,
    init_db,
    recover_running_camera_sessions,
)
from models.camera_reports import (
    cleanup_expired_camera_data,
    create_camera_session,
    delete_camera_session,
    finish_camera_session,
    format_ist_timestamp,
    get_camera_session,
    get_proof,
    get_session_average_confidences,
    get_session_counts,
    list_camera_sessions,
    list_session_filters,
    list_session_proofs,
    record_detection_batch,
    save_detection_proof,
)

from ai.detector import (
    detect_image,
    detect_camera_frame,
    get_valid_detections,
    ImageDetectionError,
    InvalidImageError,
    get_live_status,
)

import cv2

from config.database import SupabaseDatabase
from config.database import load_database_config
from services.report_service import ReportService
from config.storage import load_storage_config
from services.storage_service import StorageService, StorageUploadError
from services.image_storage_service import ImageStorageError, ImageStorageService
from services.report_file_storage_service import ReportFileStorageService
from services.detection_service import DetectionService

mimetypes.add_type("application/javascript", ".js")

# ==========================================
# Load Environment Variables
# ==========================================

load_dotenv()
load_storage_config()

# ==========================================
# Flask Configuration
# ==========================================

app = Flask(__name__)
app.jinja_env.filters["ist"] = format_ist_timestamp

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app_environment = os.getenv("APP_ENV", "development").strip().lower()
secure_cookie_default = "true" if app_environment == "production" else "false"
app.config["SESSION_COOKIE_SECURE"] = (
    os.getenv("SESSION_COOKIE_SECURE", secure_cookie_default).lower() == "true"
)
app.config["TRUSTED_PROXY_PROTO_HOPS"] = int(
    os.getenv("TRUSTED_PROXY_PROTO_HOPS", "0")
)
if not 0 <= app.config["TRUSTED_PROXY_PROTO_HOPS"] <= 5:
    raise ValueError("TRUSTED_PROXY_PROTO_HOPS must be between 0 and 5.")
if app.config["TRUSTED_PROXY_PROTO_HOPS"]:
    app.wsgi_app = ProxyFix(
        app.wsgi_app,
        x_for=0,
        x_proto=app.config["TRUSTED_PROXY_PROTO_HOPS"],
        x_host=0,
        x_port=0,
        x_prefix=0,
    )
if app_environment == "production" and not app.config["SESSION_COOKIE_SECURE"]:
    raise RuntimeError(
        "SESSION_COOKIE_SECURE must be true when APP_ENV=production."
    )
app.config["PERMANENT_SESSION_LIFETIME"] = 3600

sqlite_database_path = load_database_config().sqlite_path
app.config["DATABASE"] = str(
    sqlite_database_path
    if sqlite_database_path.is_absolute()
    else Path(app.root_path) / sqlite_database_path
)
app.config["ANALYTICS_DATABASE"] = os.path.abspath(
    os.path.expanduser(os.getenv(
        "ANALYTICS_DATABASE_PATH",
        os.path.join(app.root_path, "analytics.db"),
    ))
)
app.config["CAMERA_PROOF_FOLDER"] = os.path.abspath(os.path.expanduser(
    os.getenv(
        "CAMERA_PROOF_FOLDER",
        os.path.join(
            app.static_folder or os.path.join(app.root_path, "static"),
            "camera_proofs",
        ),
    )
))
app.config["CAMERA_PROOF_INTERVAL_SECONDS"] = float(
    os.getenv("CAMERA_PROOF_INTERVAL_SECONDS", "1")
)
if (
    not math.isfinite(app.config["CAMERA_PROOF_INTERVAL_SECONDS"])
    or app.config["CAMERA_PROOF_INTERVAL_SECONDS"] <= 0
):
    raise ValueError("CAMERA_PROOF_INTERVAL_SECONDS must be greater than zero.")
app.config["CAMERA_INFERENCE_INTERVAL_SECONDS"] = float(
    os.getenv("CAMERA_INFERENCE_INTERVAL_SECONDS", "0.2")
)
app.config["CAMERA_FRAME_INTERVAL_SECONDS"] = float(
    os.getenv("CAMERA_FRAME_INTERVAL_SECONDS", "0.5")
)
app.config["CAMERA_FRAME_MAX_BYTES"] = int(
    os.getenv("CAMERA_FRAME_MAX_BYTES", str(1024 * 1024))
)
app.config["CAMERA_FRAME_MAX_DIMENSION"] = int(
    os.getenv("CAMERA_FRAME_MAX_DIMENSION", "1280")
)
app.config["CAMERA_MAX_CONCURRENT_INFERENCES"] = int(
    os.getenv("CAMERA_MAX_CONCURRENT_INFERENCES", "1")
)
app.config["CAMERA_MAX_ACTIVE_SESSIONS"] = int(
    os.getenv("CAMERA_MAX_ACTIVE_SESSIONS", "8")
)
app.config["CAMERA_INFERENCE_SLOT_TIMEOUT_SECONDS"] = float(
    os.getenv("CAMERA_INFERENCE_SLOT_TIMEOUT_SECONDS", "2")
)
app.config["CAMERA_STOP_TIMEOUT_SECONDS"] = float(
    os.getenv("CAMERA_STOP_TIMEOUT_SECONDS", "15")
)
app.config["CAMERA_INFERENCE_IMAGE_SIZE"] = int(
    os.getenv("CAMERA_INFERENCE_IMAGE_SIZE", "480")
)
app.config["CAMERA_DISPLAY_FPS"] = float(
    os.getenv("CAMERA_DISPLAY_FPS", "10")
)
app.config["CAMERA_PROOF_JPEG_QUALITY"] = int(
    os.getenv("CAMERA_PROOF_JPEG_QUALITY", "78")
)
app.config["CAMERA_CONFIDENCE_THRESHOLD"] = float(
    os.getenv("CAMERA_CONFIDENCE_THRESHOLD", "0.55")
)
app.config["IMAGE_CONFIDENCE_THRESHOLD"] = float(
    os.getenv("IMAGE_CONFIDENCE_THRESHOLD", "0.45")
)
app.config["IMAGE_INFERENCE_SIZE"] = int(
    os.getenv("IMAGE_INFERENCE_SIZE", "1280")
)
app.config["IMAGE_NMS_IOU"] = float(
    os.getenv("IMAGE_NMS_IOU", "0.45")
)
app.config["CAMERA_REPORT_RETENTION_DAYS"] = int(
    os.getenv("CAMERA_REPORT_RETENTION_DAYS", "30")
)
app.config["MAX_UPLOAD_BYTES"] = int(
    os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024))
)
if app.config["MAX_UPLOAD_BYTES"] < 1:
    raise ValueError("MAX_UPLOAD_BYTES must be greater than zero.")
app.config["MAX_CONTENT_LENGTH"] = app.config["MAX_UPLOAD_BYTES"] + 64 * 1024
if (
    not math.isfinite(app.config["CAMERA_FRAME_INTERVAL_SECONDS"])
    or app.config["CAMERA_FRAME_INTERVAL_SECONDS"] <= 0
):
    raise ValueError("CAMERA_FRAME_INTERVAL_SECONDS must be greater than zero.")
if (
    app.config["CAMERA_FRAME_MAX_BYTES"] < 1
    or app.config["CAMERA_FRAME_MAX_BYTES"] > app.config["MAX_CONTENT_LENGTH"]
):
    raise ValueError(
        "CAMERA_FRAME_MAX_BYTES must be positive and within MAX_CONTENT_LENGTH."
    )
if app.config["CAMERA_FRAME_MAX_DIMENSION"] < 1:
    raise ValueError("CAMERA_FRAME_MAX_DIMENSION must be greater than zero.")
if not 1 <= app.config["CAMERA_MAX_CONCURRENT_INFERENCES"] <= 4:
    raise ValueError("CAMERA_MAX_CONCURRENT_INFERENCES must be between 1 and 4.")
if not 1 <= app.config["CAMERA_MAX_ACTIVE_SESSIONS"] <= 128:
    raise ValueError("CAMERA_MAX_ACTIVE_SESSIONS must be between 1 and 128.")
if (
    not math.isfinite(app.config["CAMERA_INFERENCE_SLOT_TIMEOUT_SECONDS"])
    or app.config["CAMERA_INFERENCE_SLOT_TIMEOUT_SECONDS"] <= 0
):
    raise ValueError("CAMERA_INFERENCE_SLOT_TIMEOUT_SECONDS must be greater than zero.")
if (
    not math.isfinite(app.config["CAMERA_STOP_TIMEOUT_SECONDS"])
    or app.config["CAMERA_STOP_TIMEOUT_SECONDS"] <= 0
):
    raise ValueError("CAMERA_STOP_TIMEOUT_SECONDS must be greater than zero.")
if (
    not math.isfinite(app.config["CAMERA_INFERENCE_INTERVAL_SECONDS"])
    or app.config["CAMERA_INFERENCE_INTERVAL_SECONDS"] <= 0
):
    raise ValueError("CAMERA_INFERENCE_INTERVAL_SECONDS must be greater than zero.")
if app.config["CAMERA_INFERENCE_IMAGE_SIZE"] not in {480, 640, 960}:
    raise ValueError("CAMERA_INFERENCE_IMAGE_SIZE must be 480, 640, or 960.")
if (
    not math.isfinite(app.config["CAMERA_DISPLAY_FPS"])
    or app.config["CAMERA_DISPLAY_FPS"] <= 0
):
    raise ValueError("CAMERA_DISPLAY_FPS must be greater than zero.")
if not 1 <= app.config["CAMERA_PROOF_JPEG_QUALITY"] <= 100:
    raise ValueError("CAMERA_PROOF_JPEG_QUALITY must be between 1 and 100.")
if not 0 < app.config["CAMERA_CONFIDENCE_THRESHOLD"] <= 1:
    raise ValueError("CAMERA_CONFIDENCE_THRESHOLD must be greater than 0 and at most 1.")
if (
    not math.isfinite(app.config["IMAGE_CONFIDENCE_THRESHOLD"])
    or not 0 < app.config["IMAGE_CONFIDENCE_THRESHOLD"] <= 1
):
    raise ValueError("IMAGE_CONFIDENCE_THRESHOLD must be greater than 0 and at most 1.")
if app.config["IMAGE_INFERENCE_SIZE"] not in {960, 1280, 1536}:
    raise ValueError("IMAGE_INFERENCE_SIZE must be 960, 1280, or 1536.")
if (
    not math.isfinite(app.config["IMAGE_NMS_IOU"])
    or not 0 < app.config["IMAGE_NMS_IOU"] < 1
):
    raise ValueError("IMAGE_NMS_IOU must be greater than 0 and less than 1.")
if app.config["CAMERA_REPORT_RETENTION_DAYS"] < 1:
    raise ValueError("CAMERA_REPORT_RETENTION_DAYS must be at least one.")
init_db(app.config["DATABASE"])
init_analytics_db(app.config["ANALYTICS_DATABASE"])
recover_running_camera_sessions(app.config["DATABASE"])
camera_session_lock = threading.RLock()
browser_camera_sessions: dict[str, "BrowserCameraSessionState"] = {}
camera_inference_slots = threading.BoundedSemaphore(
    app.config["CAMERA_MAX_CONCURRENT_INFERENCES"]
)
camera_session_slots = threading.BoundedSemaphore(
    app.config["CAMERA_MAX_ACTIVE_SESSIONS"]
)
cleanup_start_lock = threading.Lock()
cleanup_started = False


def _run_camera_retention_cleanup():
    while True:
        try:
            result = cleanup_expired_camera_data(
                app.config["CAMERA_PROOF_FOLDER"],
                db_path=app.config["DATABASE"],
                retention_days=app.config["CAMERA_REPORT_RETENTION_DAYS"],
            )
            if any(result.values()):
                app.logger.info("Expired camera data cleanup: %s", result)
        except Exception:
            app.logger.exception("Automatic camera-data cleanup failed")
        time.sleep(3600)


def _start_camera_retention_cleanup():
    global cleanup_started
    with cleanup_start_lock:
        if cleanup_started:
            return
        cleanup_started = True
        try:
            result = cleanup_expired_camera_data(
                app.config["CAMERA_PROOF_FOLDER"],
                db_path=app.config["DATABASE"],
                retention_days=app.config["CAMERA_REPORT_RETENTION_DAYS"],
            )
            if any(result.values()):
                app.logger.info("Expired camera data cleanup: %s", result)
        except Exception:
            app.logger.exception("Initial camera-data cleanup failed")
        threading.Thread(
            target=_run_camera_retention_cleanup,
            name="camera-data-retention",
            daemon=True,
        ).start()


_start_camera_retention_cleanup()


def _run_supabase_report_retention():
    db_config = load_database_config()
    storage = StorageService()
    if not db_config.postgres_enabled or not storage.config.enabled:
        return
    report_service = ReportService(storage)
    while True:
        try:
            removed = report_service.purge_expired_reports(db_config.database_url)
            if removed:
                app.logger.info("Expired Supabase reports cleaned: %s", removed)
        except Exception:
            app.logger.exception("Automatic Supabase report cleanup failed")
        time.sleep(3600)


threading.Thread(
    target=_run_supabase_report_retention,
    name="supabase-report-retention",
    daemon=True,
).start()

app.secret_key = os.getenv("SECRET_KEY")
if not app.secret_key:
    raise RuntimeError("SECRET_KEY must be set in the environment.")

app.config["UPLOAD_FOLDER"] = os.path.abspath(os.path.expanduser(
    os.getenv(
        "UPLOAD_FOLDER",
        os.path.join(app.instance_path, "uploads", "images"),
    )
))
app.config["OUTPUT_FOLDER"] = os.path.abspath(os.path.expanduser(
    os.getenv(
        "OUTPUT_FOLDER",
        os.path.join(app.instance_path, "output"),
    )
))

ALLOWED_EXTENSIONS = {
    "png",
    "jpg",
    "jpeg"
}


@app.before_request
def block_public_private_media():
    if request.endpoint != "static" or not request.view_args:
        return
    filename = request.view_args.get("filename", "")
    if filename.startswith(("uploads/images/", "output/", "camera_proofs/")):
        abort(404)


# ==========================================
# Allowed File
# ==========================================

def allowed_file(filename):

    return (

        "." in filename

        and

        filename.rsplit(".", 1)[1].lower()

        in

        ALLOWED_EXTENSIONS

    )


def _start_camera_session(user_id):
    with camera_session_lock:
        if load_database_config().cloud_enabled:
            db = SupabaseDatabase()
            active_rows = (
                db.client.table("camera_sessions")
                .select("session_id")
                .eq("user_id", str(user_id))
                .eq("status", "running")
                .limit(1)
                .execute()
                .data
            )
            if active_rows:
                raise RuntimeError("A camera session is already active.")
            try:
                return db.create_camera_session(str(user_id))
            except Exception:
                active_rows = (
                    db.client.table("camera_sessions")
                    .select("session_id")
                    .eq("user_id", str(user_id))
                    .eq("status", "running")
                    .limit(1)
                    .execute()
                    .data
                )
                if active_rows:
                    raise RuntimeError("A camera session is already active.")
                raise

        conn = get_db_connection(app.config["DATABASE"])
        try:
            active = conn.execute(
                """
                SELECT session_id FROM camera_sessions
                WHERE user_id = ? AND status = 'running'
                LIMIT 1
                """,
                (str(user_id),),
            ).fetchone()
        finally:
            conn.close()
        if active:
            raise RuntimeError("A camera session is already active.")

        try:
            return create_camera_session(
                user_id,
                db_path=app.config["DATABASE"],
            )
        except sqlite3.IntegrityError as error:
            conn = get_db_connection(app.config["DATABASE"])
            try:
                active = conn.execute(
                    """
                    SELECT session_id FROM camera_sessions
                    WHERE user_id = ? AND status = 'running'
                    LIMIT 1
                    """,
                    (str(user_id),),
                ).fetchone()
            finally:
                conn.close()
            if active:
                raise RuntimeError("A camera session is already active.") from error
            raise


def _cloud_database_enabled():
    return load_database_config().cloud_enabled


def _finish_cloud_camera_session(session_id, user_id, status):
    if _cloud_database_enabled():
        SupabaseDatabase().finish_camera_session(session_id, str(user_id), status)
        return
    finish_camera_session(session_id, status, db_path=app.config["DATABASE"])


def _get_cloud_camera_session(session_id, user_id):
    if _cloud_database_enabled():
        return SupabaseDatabase().get_camera_session(session_id, str(user_id))
    return get_camera_session(
            session_id,
            str(user_id),
            db_path=app.config["DATABASE"],
    )


def _list_camera_sessions_for_user(user_id, limit=20, offset=0):
    if _cloud_database_enabled():
        return SupabaseDatabase().list_camera_sessions(
            str(user_id), limit=limit, offset=offset
        )
    return list_camera_sessions(
        str(user_id),
        limit=limit,
        offset=offset,
        db_path=app.config["DATABASE"],
    )


def _safe_proof_path(image_path, session_id):
    if not isinstance(image_path, str) or "\\" in image_path:
        return None
    parts = image_path.split("/")
    if (
        len(parts) != 3
        or parts[0] != "camera_proofs"
        or parts[1] != session_id
        or parts[2] in {"", ".", ".."}
    ):
        return None

    proof_root = Path(app.config["CAMERA_PROOF_FOLDER"]).resolve()
    unresolved_folder = proof_root / session_id
    unresolved_candidate = unresolved_folder / parts[2]
    if unresolved_folder.is_symlink() or unresolved_candidate.is_symlink():
        return None
    session_folder = unresolved_folder.resolve()
    candidate = unresolved_candidate.resolve()
    if (
        session_folder.parent != proof_root
        or session_folder.name != session_id
        or candidate.parent != session_folder
        or candidate.name != parts[2]
        or not candidate.is_file()
    ):
        return None
    return candidate


def _image_storage_service():
    return ImageStorageService(
        db_path=app.config["DATABASE"],
        max_image_bytes=app.config["MAX_UPLOAD_BYTES"],
        storage_mode="local",
    )


def _report_file_storage_service():
    return ReportFileStorageService(db_path=app.config["DATABASE"])


def _send_private_image(source, mimetype, **kwargs):
    response = send_file(source, mimetype=mimetype, **kwargs)
    response.headers["Cache-Control"] = "private, no-store"
    return response


class CameraDetectionPersister:
    def __init__(self, session_id, user_id=None):
        self.session_id = session_id
        if user_id is not None:
            self.user_id = str(user_id)
        elif _cloud_database_enabled():
            raise RuntimeError("Cloud camera persistence requires an authenticated user.")
        else:
            with sqlite3.connect(app.config["DATABASE"]) as conn:
                row = conn.execute(
                    "SELECT user_id FROM camera_sessions WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
            self.user_id = row[0] if row else "unknown"
        self.interval = app.config["CAMERA_PROOF_INTERVAL_SECONDS"]
        self.database = app.config["DATABASE"]
        self.jpeg_quality = app.config["CAMERA_PROOF_JPEG_QUALITY"]
        self.jobs = queue.Queue(maxsize=8)
        self.pending_frames = []
        self.last_flush_at = time.monotonic()
        self.last_proof_at = 0.0
        self.error = None
        self.closed = False
        self.state_lock = threading.Lock()
        self.metrics = {
            "write_ms": 0.0,
            "queue_depth": 0,
            "queue_full_errors": 0,
        }
        self.worker = threading.Thread(
            target=self._run,
            name=f"camera-persistence-{session_id[:8]}",
            daemon=True,
        )
        self.worker.start()

    def __call__(self, annotated_frame, detections, captured_at):
        if self.error is not None:
            raise RuntimeError("Camera report persistence has failed.") from self.error
        with self.state_lock:
            if self.closed:
                raise RuntimeError("Camera report persistence is already closed.")
            try:
                self.jobs.put_nowait((annotated_frame, detections, captured_at))
            except queue.Full as error:
                self.metrics["queue_full_errors"] += 1
                raise RuntimeError(
                    "Camera report persistence is falling behind; the session was "
                    "stopped rather than silently dropping detections."
                ) from error
            self.metrics["queue_depth"] = self.jobs.qsize()

    def _flush_pending(self):
        if self.pending_frames:
            if _cloud_database_enabled():
                db = SupabaseDatabase()
                for captured_at, detections in self.pending_frames.copy():
                    db.record_detection_events(
                        self.session_id,
                        self.user_id,
                        detections,
                        captured_at,
                    )
            else:
                record_detection_batch(
                    self.session_id,
                    self.pending_frames.copy(),
                    db_path=self.database,
                )
            self.pending_frames.clear()
        self.last_flush_at = time.monotonic()

    def _persist_frame(self, annotated_frame, detections, captured_at):
        if detections:
            self.pending_frames.append((captured_at, detections))
        now = time.monotonic()
        if now - self.last_flush_at >= self.interval:
            self._flush_pending()
        if not detections or now - self.last_proof_at < self.interval:
            return

        self._flush_pending()
        filename = f"{time.time_ns()}.jpg"
        relative_path = f"camera_proofs/{self.session_id}/{filename}"
        encoded, image_data = cv2.imencode(
            ".jpg",
            annotated_frame,
            [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality],
        )
        if not encoded:
            raise RuntimeError(
                f"Could not encode a detection proof for {self.session_id}."
            )
        stored_image = _image_storage_service().save_image(
            self.user_id,
            image_data.tobytes(),
            filename,
            "image/jpeg",
            "camera_proof",
            report_id=None if _cloud_database_enabled() else self.session_id,
            image_variant="proof",
            source_key=(
                f"camera-session:{self.session_id}:{filename}"
                if _cloud_database_enabled()
                else None
            ),
        )
        relative_path = f"sqlite:{stored_image['image_id']}"
        labels = Counter(str(item["class_name"]) for item in detections)
        try:
            if _cloud_database_enabled():
                SupabaseDatabase().save_camera_proof(
                    self.session_id,
                    self.user_id,
                    "sqlite",
                    stored_image["image_id"],
                    captured_at,
                    dict(labels),
                )
            else:
                save_detection_proof(
                    self.session_id,
                    relative_path,
                    labels,
                    detections,
                    db_path=self.database,
                    captured_at=captured_at,
                    stored_image_id=(
                        stored_image["image_id"] if stored_image else None
                    ),
                )
        except Exception:
            if stored_image is not None:
                try:
                    _image_storage_service().delete_image(
                        stored_image["image_id"],
                        self.user_id,
                    )
                except Exception:
                    app.logger.exception(
                        "Could not clean up an unsaved proof image %s",
                        stored_image["image_id"],
                    )
            raise
        self.last_proof_at = now

    def _run(self):
        while True:
            try:
                job = self.jobs.get(timeout=0.25)
            except queue.Empty:
                with self.state_lock:
                    should_close = self.closed
                if not should_close:
                    continue
                try:
                    self._flush_pending()
                except Exception as error:
                    self.error = self.error or error
                    app.logger.exception(
                        "Could not flush final camera detections for %s",
                        self.session_id,
                    )
                return
            self.metrics["queue_depth"] = self.jobs.qsize()

            if self.error is None:
                started_at = time.perf_counter()
                try:
                    self._persist_frame(*job)
                except Exception as error:
                    self.error = error
                    app.logger.exception(
                        "Camera detection persistence failed for session %s",
                        self.session_id,
                    )
                finally:
                    self.metrics["write_ms"] = (
                        time.perf_counter() - started_at
                    ) * 1000

    def flush(self):
        with self.state_lock:
            self.closed = True
        self.worker.join(timeout=10)
        if self.worker.is_alive():
            raise RuntimeError(
                f"Camera persistence worker did not stop for {self.session_id}."
            )
        if self.error is not None:
            raise RuntimeError(
                f"Camera persistence failed for {self.session_id}."
            ) from self.error


def _camera_detection_callback(session_id, user_id=None):
    return CameraDetectionPersister(session_id, user_id=user_id)


@dataclass
class BrowserCameraSessionState:
    persister: CameraDetectionPersister
    capacity_slot_held: bool = True
    processing_lock: threading.Lock = field(default_factory=threading.Lock)
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_frame_at: float = 0.0
    last_inference_at: float = 0.0
    frame_count: int = 0
    inference_fps: float = 0.0
    inference_ms: float = 0.0
    latest_counts: dict[str, int] = field(default_factory=dict)
    error: str | None = None


def _finalize_browser_camera_session(session_id, user_id):
    camera_session = _get_cloud_camera_session(session_id, user_id)
    if camera_session is None:
        return None, None
    if camera_session["status"] != "running":
        return camera_session, None

    with camera_session_lock:
        state = browser_camera_sessions.get(session_id)

    warning = None
    final_status = "error"
    if state is not None:
        if not state.processing_lock.acquire(
            timeout=app.config["CAMERA_STOP_TIMEOUT_SECONDS"]
        ):
            raise RuntimeError(
                "A browser camera frame is still processing; retry Stop shortly."
            )
        try:
            try:
                state.persister.flush()
            except Exception as error:
                if state.persister.worker.is_alive():
                    raise RuntimeError(
                        f"Camera persistence is still pending: {error}"
                    ) from error
                warning = f"Some camera results could not be saved: {error}"
                app.logger.exception(
                    "Camera persistence failed while finalizing session %s",
                    session_id,
                )
            if state.frame_count:
                final_status = (
                    "completed"
                    if state.error is None and warning is None
                    else "error"
                )
            else:
                warning = warning or "No camera frames were processed."
            _finish_cloud_camera_session(session_id, user_id, final_status)
        finally:
            state.processing_lock.release()
    else:
        warning = "Camera processing state was unavailable; session marked as failed."
        _finish_cloud_camera_session(session_id, user_id, "error")

    with camera_session_lock:
        if browser_camera_sessions.get(session_id) is state:
            browser_camera_sessions.pop(session_id, None)
            if state.capacity_slot_held:
                state.capacity_slot_held = False
                camera_session_slots.release()
    return _get_cloud_camera_session(session_id, user_id), warning


def _session_duration(started_at, ended_at):
    start = datetime.fromisoformat(started_at)
    end = datetime.fromisoformat(ended_at) if ended_at else datetime.now(timezone.utc)
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    seconds = max(0, int((end - start).total_seconds()))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def _get_camera_report(session_id, user_id):
    report = _get_cloud_camera_session(session_id, user_id)
    if report is None:
        return None
    report["duration"] = _session_duration(
        report["started_at"],
        report["ended_at"],
    )
    if _cloud_database_enabled():
        report["counts"] = SupabaseDatabase().get_session_counts(session_id, str(user_id))
    else:
        report["counts"] = get_session_counts(
            session_id,
            db_path=app.config["DATABASE"],
        )
    report["total_unique_objects"] = sum(
        item["unique_count"] for item in report["counts"]
    )
    if _cloud_database_enabled():
        report["average_confidences"] = []
    else:
        report["average_confidences"] = get_session_average_confidences(
            session_id,
            db_path=app.config["DATABASE"],
        )
    for item in report["counts"]:
        item["unique_person_estimate"] = (
            item["unique_count"] if item["class_name"] == "person" else 0
        )
        item["tracker_id_count"] = item["tracked_count"]
        item["detection_observations"] = item["raw_event_count"]
    report["unique_person_estimate"] = sum(
        item["unique_person_estimate"] for item in report["counts"]
    )
    report["tracker_id_count"] = sum(
        item["tracker_id_count"] for item in report["counts"]
    )
    report["detection_observations"] = report["total_detection_events"]
    if _cloud_database_enabled():
        proofs = SupabaseDatabase().list_session_proofs(session_id, str(user_id))
    else:
        proofs = list_session_proofs(
            session_id,
            user_id,
            db_path=app.config["DATABASE"],
        )
    if _cloud_database_enabled():
        report["proofs"] = proofs
    else:
        report["proofs"] = [
            proof for proof in proofs
            if proof.get("stored_image_id")
            or _safe_proof_path(proof["image_path"], session_id)
        ]
    report["proof_count"] = len(report["proofs"])
    return report


def get_user_detection_summary(user_id):
    conn = sqlite3.connect(app.config["ANALYTICS_DATABASE"])
    cursor = conn.cursor()

    cursor.execute(
        "SELECT COUNT(DISTINCT image_name) FROM detections WHERE user_id = ?",
        (user_id,)
    )
    total_images = cursor.fetchone()[0]

    cursor.execute(
        "SELECT COALESCE(SUM(object_count), 0) FROM detections WHERE user_id = ?",
        (user_id,)
    )
    total_objects = cursor.fetchone()[0]

    cursor.execute("""
        SELECT object_name, SUM(object_count) AS total_count
        FROM detections
        WHERE user_id = ?
        GROUP BY object_name
        ORDER BY total_count DESC
        LIMIT 1
    """, (user_id,))
    top_row = cursor.fetchone()
    top_object = top_row[0] if top_row else "N/A"

    cursor.execute("""
        SELECT object_name, SUM(object_count) AS total_count
        FROM detections
        WHERE user_id = ?
        GROUP BY object_name
        ORDER BY total_count DESC
    """, (user_id,))
    object_rows = cursor.fetchall()

    cursor.execute("""
        SELECT
            DATE(detected_at) AS date_label,
            SUM(object_count) AS total_objects,
            MAX(detected_at) AS latest_detected
        FROM detections
        WHERE user_id = ?
        GROUP BY DATE(detected_at)
        ORDER BY latest_detected DESC
        LIMIT 7
    """, (user_id,))
    daily_rows = cursor.fetchall()

    cursor.execute("""
        SELECT
            image_name,
            SUM(object_count) AS total_objects,
            MAX(detected_at) AS detected_at
        FROM detections
        WHERE user_id = ?
        GROUP BY image_name
        ORDER BY detected_at DESC
        LIMIT 5
    """, (user_id,))
    recent_rows = cursor.fetchall()

    conn.close()

    chart_labels = [row[0] for row in object_rows]
    chart_values = [int(row[1]) for row in object_rows]
    daily_labels = [row[0] for row in reversed(daily_rows)]
    daily_values = [int(row[1]) for row in reversed(daily_rows)]

    history = []
    for row in recent_rows:
        history.append({
            "image_name": row[0],
            "total_objects": int(row[1]),
            "detected_at": row[2]
        })

    return {
        "total_images": total_images,
        "total_objects": total_objects,
        "top_object": top_object,
        "chart_labels": chart_labels,
        "chart_values": chart_values,
        "daily_labels": daily_labels,
        "daily_values": daily_values,
        "history": history,
        "has_data": total_images > 0 or total_objects > 0
    }

# ==========================================
# Login Required
# ==========================================

def login_required(f):

    @wraps(f)

    def decorated(*args, **kwargs):
        user = session.get("user")
        if not isinstance(user, dict) or not user.get("firebase_authenticated"):
            session.pop("user", None)
            flash(
                "Please login first",
                "warning"
            )
            return redirect(
                url_for("login")
            )
        uid = user.get("uid")
        user_id = user.get("user_id")
        expires_at = user.get("auth_expires_at")
        if (
            not isinstance(uid, str)
            or not uid
            or user_id != uid
        ):
            session.clear()
            flash("Invalid authenticated identity.", "warning")
            return redirect(url_for("login"))
        if isinstance(expires_at, (int, float)):
            if datetime.now(timezone.utc).timestamp() >= float(expires_at):
                session.clear()
                flash("Your login session has expired.", "warning")
                return redirect(url_for("login"))
        return f(*args, **kwargs)

    return decorated


def same_origin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        origin = request.headers.get("Origin")
        referer = request.headers.get("Referer")
        candidate = origin or referer
        if candidate:
            from urllib.parse import urlsplit
            parsed = urlsplit(candidate)
            allowed_host = request.host
            if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != allowed_host.lower():
                abort(403)
        return f(*args, **kwargs)
    return decorated

# ==========================================
# Home
# ==========================================

@app.route("/")
def home():

    if "user" in session:

        return redirect(

            url_for("dashboard")

        )

    return render_template(

        "home.html"

    )



# ==========================================
# Login Page
# ==========================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if "user" in session:
        return redirect(url_for("dashboard"))

    # Firebase Google Login only
    if request.method == "POST":

        flash(
            "Please use Google Login.",
            "warning"
        )

    return render_template("login.html")
# ==========================================
# Dashboard
# ==========================================
@app.route("/dashboard")
@login_required
def dashboard():

    summary = get_user_detection_summary(session["user"]["user_id"])

    return render_template(
        "dashboard.html",
        user=session["user"],
        history=summary["history"],
        has_data=summary["has_data"],
        total_images=summary["total_images"],
        total_objects=summary["total_objects"],
        top_object=summary["top_object"]
    )


# ==========================================
# Image Detection Page
# ==========================================
@app.route("/image")
@login_required
def image():

    return render_template(
        "image.html",
        user=session["user"]
    )


# ==========================================
# Live Camera Page
# ==========================================
@app.route("/camera")
@login_required
def camera():
    user_id = session["user"]["user_id"]
    page = max(1, request.args.get("page", 1, type=int) or 1)
    per_page = 10
    query = request.args.get("q", "").strip()[:100]
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    session_filter = request.args.get("session_id", "").strip()
    try:
        if _cloud_database_enabled():
            reports, total = SupabaseDatabase().list_camera_sessions(
                user_id,
                limit=per_page,
                offset=(page - 1) * per_page,
            )
        else:
            reports, total = list_camera_sessions(
                user_id,
                search=query,
                start_date=start_date,
                end_date=end_date,
                session_id=session_filter,
                limit=per_page,
                offset=(page - 1) * per_page,
                db_path=app.config["DATABASE"],
            )
    except sqlite3.Error:
        app.logger.exception(
            "Could not query camera reports for user %s from %s",
            user_id,
            app.config["DATABASE"],
        )
        abort(500)
    page_count = max(1, (total + per_page - 1) // per_page)
    if page > page_count:
        page = page_count
        try:
            if _cloud_database_enabled():
                reports, _ = SupabaseDatabase().list_camera_sessions(
                    user_id,
                    limit=per_page,
                    offset=(page - 1) * per_page,
                )
            else:
                reports, _ = list_camera_sessions(
                    user_id,
                    search=query,
                    start_date=start_date,
                    end_date=end_date,
                    session_id=session_filter,
                    limit=per_page,
                    offset=(page - 1) * per_page,
                    db_path=app.config["DATABASE"],
                )
        except sqlite3.Error:
            app.logger.exception(
                "Could not query camera reports for user %s from %s",
                user_id,
                app.config["DATABASE"],
            )
            abort(500)
    try:
        for report in reports:
            report["duration"] = _session_duration(
                report["started_at"],
                report["ended_at"],
            )
            report["started_at_ist"] = format_ist_timestamp(report["started_at"])
            report["ended_at_ist"] = format_ist_timestamp(report["ended_at"])
            if _cloud_database_enabled():
                report["object_counts"] = SupabaseDatabase().get_session_counts(
                    report["session_id"],
                    user_id,
                )
                report["proofs"] = SupabaseDatabase().list_session_proofs(
                    report["session_id"],
                    user_id,
                )
            else:
                report["object_counts"] = get_session_counts(
                    report["session_id"],
                    db_path=app.config["DATABASE"],
                )
                report["proofs"] = [
                    proof for proof in list_session_proofs(
                        report["session_id"],
                        user_id,
                        db_path=app.config["DATABASE"],
                    )
                    if proof.get("stored_image_id")
                    or _safe_proof_path(
                        proof["image_path"],
                        report["session_id"],
                    )
                ]
            report["total_unique_objects"] = sum(
                item["unique_count"] for item in report["object_counts"]
            )
            for item in report["object_counts"]:
                item["unique_person_estimate"] = (
                    item["unique_count"]
                    if item["class_name"] == "person"
                    else 0
                )
                item["tracker_id_count"] = item["tracked_count"]
                item["detection_observations"] = item["raw_event_count"]
            report["proof_count"] = len(report["proofs"])
            for proof in report["proofs"]:
                proof["captured_at_ist"] = format_ist_timestamp(proof["captured_at"])
                proof["view_url"] = url_for("view_detection_proof", proof_id=proof["id"])
                proof["download_url"] = url_for(
                    "download_detection_proof",
                    proof_id=proof["id"],
                )
        report_filters = list_session_filters(
            user_id,
            db_path=app.config["DATABASE"],
        )
    except sqlite3.Error:
        app.logger.exception(
            "Could not load camera report details for user %s from %s",
            user_id,
            app.config["DATABASE"],
        )
        abort(500)
    return render_template(
        "camera.html",
        user=session["user"],
        reports=reports,
        filters=report_filters,
        total_reports=total,
        page=page,
        page_count=page_count,
        query=query,
        start_date=start_date,
        end_date=end_date,
        session_filter=session_filter,
    )


@app.route("/camera/reports")
@login_required
def camera_reports():
    return redirect(url_for("camera"))


@app.route("/camera/reports/<session_id>")
@login_required
def camera_report_detail(session_id):
    if _get_cloud_camera_session(
        session_id,
        session["user"]["user_id"],
    ) is None:
        abort(404)
    return redirect(url_for("camera", session_id=session_id))


@app.route("/camera/reports/<session_id>/download.csv")
@login_required
def download_camera_report_csv(session_id):
    report = _get_camera_report(session_id, session["user"]["user_id"])
    if report is None:
        abort(404)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([
        "report_id",
        "internal_session_id",
        "started_at_ist",
        "ended_at_ist",
        "duration",
        "status",
        "object_class",
        "unique_object_estimates",
        "unique_tracker_ids",
        "unique_bbox_fallback_estimates",
        "detection_observations",
        "total_unique_object_estimates",
        "total_detection_observations",
        "proof_images",
        "unique_person_estimate",
        "tracker_id_count",
    ])
    if report["counts"]:
        for item in report["counts"]:
            writer.writerow([
                report["public_report_id"],
                report["session_id"],
                format_ist_timestamp(report["started_at"]),
                format_ist_timestamp(report["ended_at"]),
                report["duration"],
                report["status"],
                item["class_name"],
                item["unique_count"],
                item["tracked_count"],
                item["fallback_count"],
                item["raw_event_count"],
                report["total_unique_objects"],
                report["total_detection_events"],
                report["proof_count"],
                item["unique_person_estimate"],
                item["tracker_id_count"],
            ])
    else:
        writer.writerow([
            report["public_report_id"],
            report["session_id"],
            format_ist_timestamp(report["started_at"]),
            format_ist_timestamp(report["ended_at"]),
            report["duration"],
            report["status"],
            "",
            0,
            0,
            0,
            0,
            report["total_unique_objects"],
            report["total_detection_events"],
            report["proof_count"],
            0,
            0,
        ])
    csv_bytes = output.getvalue().encode("utf-8-sig")
    try:
        _report_file_storage_service().save_report(
            session["user"]["user_id"],
            session_id,
            "csv",
            csv_bytes,
            report["public_report_id"],
        )
    except (sqlite3.Error, ValueError, PermissionError):
        app.logger.exception(
            "Could not save CSV report %s to SQLite",
            report["public_report_id"],
        )
        abort(503, description="The report could not be saved. Please retry.")
    return send_file(
        io.BytesIO(csv_bytes),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"{report['public_report_id']}.csv",
    )


def _draw_camera_report_page(canvas, document):
    from reportlab.lib import colors
    from reportlab.lib.units import inch

    page_width, page_height = document.pagesize
    canvas.saveState()
    canvas.translate(page_width / 2, page_height / 2)
    canvas.rotate(35)
    canvas.setFillColor(colors.HexColor("#ECEFF3"))
    canvas.setFont("Helvetica-Bold", 34)
    canvas.drawCentredString(0, 0, "AI NANO COUNTER")
    canvas.restoreState()

    canvas.saveState()
    canvas.setStrokeColor(colors.HexColor("#D7DCE3"))
    canvas.setLineWidth(0.5)
    canvas.line(
        0.75 * inch,
        0.62 * inch,
        page_width - 0.75 * inch,
        0.62 * inch,
    )
    canvas.setFillColor(colors.HexColor("#667085"))
    canvas.setFont("Helvetica", 8)
    canvas.drawString(
        0.75 * inch,
        0.42 * inch,
        "AI NANO COUNTER | LIVE CAMERA REPORT",
    )
    canvas.drawRightString(
        page_width - 0.75 * inch,
        0.42 * inch,
        f"Page {document.page}",
    )
    canvas.restoreState()


@app.route("/camera/reports/<session_id>/download.pdf")
@login_required
def download_camera_report_pdf(session_id):
    try:
        report = _get_camera_report(session_id, session["user"]["user_id"])
    except sqlite3.Error:
        app.logger.exception("Could not load camera report %s for PDF", session_id)
        abort(500, description="The saved camera report could not be loaded.")
    if report is None:
        abort(404)

    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import inch
        from reportlab.platypus import (
            Image,
            KeepTogether,
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )
        from xml.sax.saxutils import escape
    except ImportError:
        app.logger.exception("ReportLab is unavailable for camera PDF generation")
        abort(503, description="PDF generation is unavailable. Install the project dependencies and retry.")

    output = io.BytesIO()
    document = SimpleDocTemplate(
        output,
        pagesize=letter,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=0.78 * inch,
        bottomMargin=0.78 * inch,
        pageCompression=0,
        title=f"Live Camera Report {report['public_report_id']}",
        author="AI Nano Counter",
    )
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        name="CameraReportSubtitle",
        parent=styles["BodyText"],
        alignment=TA_CENTER,
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#475467"),
        spaceAfter=10,
    ))
    styles.add(ParagraphStyle(
        name="CameraReportBody",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#344054"),
    ))
    styles.add(ParagraphStyle(
        name="CameraReportLabel",
        parent=styles["BodyText"],
        fontName="Helvetica-Bold",
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#475467"),
    ))
    styles.add(ParagraphStyle(
        name="CameraReportNotice",
        parent=styles["BodyText"],
        fontName="Helvetica-Bold",
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor("#7A4B00"),
        backColor=colors.HexColor("#FFF7E6"),
        borderColor=colors.HexColor("#F2D28B"),
        borderWidth=0.6,
        borderPadding=8,
        spaceAfter=14,
    ))
    styles.add(ParagraphStyle(
        name="CameraReportClosing",
        parent=styles["BodyText"],
        alignment=TA_CENTER,
        fontName="Helvetica-Bold",
        fontSize=15,
        leading=20,
        textColor=colors.HexColor("#16233B"),
    ))
    styles.add(ParagraphStyle(
        name="CameraReportBrand",
        parent=styles["BodyText"],
        alignment=TA_CENTER,
        fontName="Helvetica-Bold",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#9A761E"),
    ))
    story = [
        Paragraph("AI NANO COUNTER", styles["Title"]),
        Paragraph("Live Camera Session Report", styles["CameraReportSubtitle"]),
        Paragraph(
            "IMPORTANT NOTICE: This generated report is automatically deleted "
            "after 30 days. Please download and save a copy for your records.",
            styles["CameraReportNotice"],
        ),
        Paragraph(
            "Server-side session data and proof images are removed on the "
            "30-day schedule. This PDF is generated at download time and is not "
            "retained by the application; downloaded copies cannot be deleted "
            "remotely.",
            styles["CameraReportBody"],
        ),
        Spacer(1, 0.12 * inch),
    ]
    details = [
        ("Report ID", report["public_report_id"]),
        ("Date and time (IST)", format_ist_timestamp(report["started_at"])),
        ("Ended (IST)", format_ist_timestamp(report["ended_at"]) or "In progress"),
        ("Duration", report["duration"]),
        ("Detection mode", "Live Camera"),
        ("Status", report["status"].title()),
        ("Estimated unique objects", str(report["total_unique_objects"])),
    ]
    details_table = Table(
        [
            [
                Paragraph(escape(label), styles["CameraReportLabel"]),
                Paragraph(escape(value), styles["CameraReportBody"]),
            ]
            for label, value in details
        ],
        colWidths=[1.65 * inch, 5.35 * inch],
        hAlign="LEFT",
    )
    details_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F2F4F7")),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#E4E7EC")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(details_table)
    story.extend([
        Spacer(1, 0.25 * inch),
        Paragraph("Object category counts", styles["Heading2"]),
        Paragraph(
            "Counts are session-level estimates. Stable ByteTrack IDs are counted "
            "once per session; short ID changes are spatially re-associated when "
            "the stored boxes support a match. Occlusion, missed detections, and "
            "long gaps can still affect identity estimates.",
            styles["CameraReportBody"],
        ),
        Spacer(1, 0.1 * inch),
    ])
    count_rows = [[
        Paragraph("Object category", styles["CameraReportLabel"]),
        Paragraph("Unique count estimate", styles["CameraReportLabel"]),
        Paragraph("Average confidence", styles["CameraReportLabel"]),
    ]]
    count_rows.extend([
        [
            Paragraph(escape(item["class_name"].title()), styles["CameraReportBody"]),
            Paragraph(str(item["unique_count"]), styles["CameraReportBody"]),
            Paragraph(
                (
                    f"{report['average_confidences'][item['class_name']] * 100:.1f}%"
                    if item["class_name"] in report["average_confidences"]
                    else "N/A"
                ),
                styles["CameraReportBody"],
            ),
        ]
        for item in report["counts"]
    ])
    if len(count_rows) == 1:
        count_rows.append([
            Paragraph("No detections", styles["CameraReportBody"]),
            Paragraph("0", styles["CameraReportBody"]),
            Paragraph("N/A", styles["CameraReportBody"]),
        ])
    count_table = Table(
        count_rows,
        colWidths=[3.25 * inch, 1.9 * inch, 1.85 * inch],
        repeatRows=1,
        style=[
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F2E8C9")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D0D5DD")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ],
    )
    story.append(count_table)
    proof_images = []
    storage = None
    for proof in report["proofs"][:12]:
        if proof.get("stored_image_id"):
            proof_bytes = _image_storage_service().get_image_bytes(
                proof["stored_image_id"],
                session["user"]["user_id"],
            )
            if proof_bytes is None:
                app.logger.error(
                    "Stored camera proof %s is missing for report %s",
                    proof["stored_image_id"],
                    report["public_report_id"],
                )
                abort(
                    503,
                    description="A saved camera proof could not be loaded for this PDF.",
                )
            proof_images.append(
                Image(
                    io.BytesIO(proof_bytes),
                    width=3.0 * inch,
                    height=1.7 * inch,
                    kind="proportional",
                )
            )
        elif (
            proof.get("storage_bucket") == "sqlite"
            and proof.get("storage_path")
        ):
            proof_bytes = _image_storage_service().get_image_bytes(
                proof["storage_path"],
                session["user"]["user_id"],
            )
            if proof_bytes is None:
                app.logger.error(
                    "Stored camera proof %s is missing for report %s",
                    proof["storage_path"],
                    report["public_report_id"],
                )
                abort(
                    503,
                    description="A saved camera proof could not be loaded for this PDF.",
                )
            proof_images.append(
                Image(
                    io.BytesIO(proof_bytes),
                    width=3.0 * inch,
                    height=1.7 * inch,
                    kind="proportional",
                )
            )
        elif proof.get("storage_bucket") and proof.get("storage_path"):
            try:
                if storage is None:
                    storage = StorageService()
                image_source = io.BytesIO(
                    storage.download(
                        proof["storage_bucket"],
                        proof["storage_path"],
                    )
                )
            except StorageUploadError:
                app.logger.exception(
                    "Could not load cloud proof for camera report %s",
                    report["public_report_id"],
                )
                abort(
                    503,
                    description="A saved camera proof could not be loaded for this PDF.",
                )
            proof_images.append(
                Image(
                    image_source,
                    width=3.0 * inch,
                    height=1.7 * inch,
                    kind="proportional",
                )
            )
        else:
            path = _safe_proof_path(proof.get("image_path"), session_id)
            if path is not None:
                proof_images.append(
                    Image(
                        str(path),
                        width=3.0 * inch,
                        height=1.7 * inch,
                        kind="proportional",
                    )
                )
    if proof_images:
        story.extend([
            Spacer(1, 0.25 * inch),
            Paragraph(
                f"Detection evidence (latest {len(proof_images)} of "
                f"{report['proof_count']} saved images)",
                styles["Heading2"],
            ),
            Table(
                [
                    proof_images[index:index + 2]
                    for index in range(0, len(proof_images), 2)
                ],
                colWidths=[3.5 * inch, 3.5 * inch],
                style=[
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 3),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ],
            ),
        ])
    closing = Table(
        [[
            Paragraph("THANK YOU FOR VISITING OUR SITE", styles["CameraReportClosing"]),
        ], [
            Paragraph("AI NANO COUNTER", styles["CameraReportBrand"]),
        ]],
        colWidths=[7.0 * inch],
        style=[
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8F6EF")),
            ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#E5D7AB")),
            ("TOPPADDING", (0, 0), (-1, 0), 12),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 5),
            ("TOPPADDING", (0, 1), (-1, 1), 2),
            ("BOTTOMPADDING", (0, 1), (-1, 1), 12),
        ],
    )
    story.append(KeepTogether([Spacer(1, 0.35 * inch), closing]))
    try:
        document.build(
            story,
            onFirstPage=_draw_camera_report_page,
            onLaterPages=_draw_camera_report_page,
        )
    except Exception:
        app.logger.exception(
            "Could not generate PDF for camera report %s",
            report["public_report_id"],
        )
        abort(503, description="The camera report PDF could not be generated. Please retry.")
    output.seek(0)
    pdf_bytes = output.getvalue()
    try:
        _report_file_storage_service().save_report(
            session["user"]["user_id"],
            session_id,
            "pdf",
            pdf_bytes,
            report["public_report_id"],
        )
    except (sqlite3.Error, ValueError, PermissionError):
        app.logger.exception(
            "Could not save PDF report %s to SQLite",
            report["public_report_id"],
        )
        abort(503, description="The report could not be saved. Please retry.")
    output = io.BytesIO(pdf_bytes)
    return send_file(
        output,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"{report['public_report_id']}.pdf",
    )


@app.route("/camera/proofs")
@login_required
def detection_proof_gallery():
    return redirect(url_for("camera"))


@app.route("/camera/proofs/<int:proof_id>/view")
@login_required
def view_detection_proof(proof_id):
    if _cloud_database_enabled():
        proof = SupabaseDatabase().get_proof(
            proof_id,
            session["user"]["user_id"],
        )
        if proof is None:
            abort(404)
        if proof["storage_bucket"] == "sqlite":
            image_bytes = _image_storage_service().get_image_bytes(
                proof["storage_path"],
                session["user"]["user_id"],
            )
            if image_bytes is None:
                abort(404)
            return _send_private_image(
                io.BytesIO(image_bytes),
                mimetype="image/jpeg",
            )
        storage = StorageService()
        signed = storage.signed_url(
            proof["storage_bucket"],
            proof["storage_path"],
        )
        return redirect(signed)
    proof = get_proof(
        proof_id,
        session["user"]["user_id"],
        db_path=app.config["DATABASE"],
    )
    if proof is None:
        abort(404)
    if proof.get("stored_image_id"):
        image_bytes = _image_storage_service().get_image_bytes(
            proof["stored_image_id"],
            session["user"]["user_id"],
        )
        if image_bytes is None:
            abort(404)
        return _send_private_image(
            io.BytesIO(image_bytes),
            mimetype="image/jpeg",
        )
    storage = StorageService()
    if storage.config.enabled and "/" in proof["image_path"]:
        parts = proof["image_path"].split("/", 1)
        if len(parts) == 2:
            return redirect(storage.signed_url(parts[0], parts[1]))
    path = _safe_proof_path(proof["image_path"], proof["session_id"])
    if path is None:
        abort(404)
    return _send_private_image(path, mimetype="image/jpeg")


@app.route("/camera/proofs/<int:proof_id>/download")
@login_required
def download_detection_proof(proof_id):
    if _cloud_database_enabled():
        proof = SupabaseDatabase().get_proof(
            proof_id,
            session["user"]["user_id"],
        )
        if proof is None:
            abort(404)
        if proof["storage_bucket"] == "sqlite":
            image_bytes = _image_storage_service().get_image_bytes(
                proof["storage_path"],
                session["user"]["user_id"],
            )
            if image_bytes is None:
                abort(404)
            return _send_private_image(
                io.BytesIO(image_bytes),
                mimetype="image/jpeg",
                as_attachment=True,
                download_name=f"proof-{proof_id}.jpg",
            )
        storage = StorageService()
        return redirect(storage.signed_url(
            proof["storage_bucket"],
            proof["storage_path"],
        ))
    proof = get_proof(
        proof_id,
        session["user"]["user_id"],
        db_path=app.config["DATABASE"],
    )
    if proof is None:
        abort(404)
    if proof.get("stored_image_id"):
        image_bytes = _image_storage_service().get_image_bytes(
            proof["stored_image_id"],
            session["user"]["user_id"],
        )
        if image_bytes is None:
            abort(404)
        return _send_private_image(
            io.BytesIO(image_bytes),
            mimetype="image/jpeg",
            as_attachment=True,
            download_name=f"{proof['public_report_id']}-proof-{proof_id}.jpg",
        )
    storage = StorageService()
    if storage.config.enabled and "/" in proof["image_path"]:
        parts = proof["image_path"].split("/", 1)
        if len(parts) == 2:
            return redirect(storage.signed_url(parts[0], parts[1]))
    path = _safe_proof_path(proof["image_path"], proof["session_id"])
    if path is None:
        abort(404)
    return _send_private_image(
        path,
        mimetype="image/jpeg",
        as_attachment=True,
        download_name=f"{proof['public_report_id']}-proof-{proof_id}.jpg",
    )


@app.route("/camera/reports/<session_id>/delete", methods=["POST"])
@login_required
@same_origin_required
def delete_camera_report(session_id):
    user_id = session["user"]["user_id"]
    report = _get_cloud_camera_session(
        session_id,
        user_id,
    )
    if report is None:
        abort(404)

    if report["status"] == "running":
        try:
            _finalize_browser_camera_session(
                session_id,
                user_id,
            )
        except Exception:
            app.logger.exception(
                "Could not finalize camera session %s before deletion",
                session_id,
            )
            flash("The report could not be deleted because its session did not finalize.", "danger")
            return redirect(url_for("camera"))
        if session.get("camera_session_id") == session_id:
            session.pop("camera_session_id", None)

    try:
        if _cloud_database_enabled():
            db = SupabaseDatabase()
            cloud_proofs = db.list_session_proofs(session_id, user_id)
            deleted = db.delete_camera_session(session_id, user_id)
            image_paths = [
                f"{proof['storage_bucket']}/{proof['storage_path']}"
                for proof in cloud_proofs
            ]
        else:
            deleted, image_paths = delete_camera_session(
                session_id,
                user_id,
                db_path=app.config["DATABASE"],
            )
    except sqlite3.Error:
        app.logger.exception("Could not delete camera report %s", session_id)
        flash("The report could not be deleted. Please try again.", "danger")
        return redirect(url_for("camera"))
    if not deleted:
        abort(404)

    cleanup_failed = False
    if _cloud_database_enabled():
        image_storage = _image_storage_service()
        for item in image_paths:
            bucket, separator, image_id = item.partition("/")
            if bucket != "sqlite" or not separator:
                continue
            try:
                image_storage.delete_image(image_id, user_id)
            except sqlite3.Error:
                cleanup_failed = True
                app.logger.exception(
                    "Could not delete SQLite camera proof %s for session %s",
                    image_id,
                    session_id,
                )
    else:
        for image_path in image_paths:
            path = _safe_proof_path(image_path, session_id)
            if path is not None:
                try:
                    path.unlink()
                except OSError:
                    cleanup_failed = True
                    app.logger.exception(
                        "Could not delete camera proof image %s for session %s",
                        path,
                        session_id,
                    )
    session_folder = Path(app.config["CAMERA_PROOF_FOLDER"]) / session_id
    try:
        session_folder.rmdir()
    except FileNotFoundError:
        pass
    except OSError:
        cleanup_failed = True
        app.logger.exception(
            "Could not remove camera proof folder for session %s",
            session_id,
        )
    try:
        _report_file_storage_service().delete_session_reports(session_id, user_id)
    except sqlite3.Error:
        cleanup_failed = True
        app.logger.exception(
            "Could not delete saved report files for session %s",
            session_id,
        )
    if cleanup_failed:
        flash(
            "The report was deleted, but one or more proof files could not be removed.",
            "warning",
        )
    else:
        flash("Live camera report and its proof images were deleted.", "success")
    return redirect(url_for("camera"))


# ==========================================
# Reports Page
# ==========================================
@app.route("/reports")
@login_required
def reports():

    summary = get_user_detection_summary(session["user"]["user_id"])

    history = []
    for item in summary["history"]:
        history.append({
            "image_name": item["image_name"],
            "total_objects": item["total_objects"],
            "detected_at": item["detected_at"]
        })

    try:
        camera_reports, camera_report_total = _list_camera_sessions_for_user(
            session["user"]["user_id"],
            limit=5,
        )
        for report in camera_reports:
            if _cloud_database_enabled():
                report["object_counts"] = SupabaseDatabase().get_session_counts(
                    report["session_id"], session["user"]["user_id"]
                )
            else:
                report["object_counts"] = get_session_counts(
                    report["session_id"],
                    db_path=app.config["DATABASE"],
                )
    except sqlite3.Error:
        app.logger.exception(
            "Could not load camera reports for user %s from %s",
            session["user"]["user_id"],
            app.config["DATABASE"],
        )
        abort(500)

    return render_template(
        "reports.html",
        total_images=summary["total_images"],
        total_objects=summary["total_objects"],
        top_object=summary["top_object"],
        history=history,
        chart_labels=summary["chart_labels"],
        chart_values=summary["chart_values"],
        daily_labels=summary["daily_labels"],
        daily_values=summary["daily_values"],
        has_data=summary["has_data"],
        camera_reports=camera_reports,
        camera_report_total=camera_report_total,
        user=session["user"]
    )
# ==========================================
# Detect Image
# ==========================================
@app.route("/detect", methods=["POST"])
@login_required
@same_origin_required
def detect():

    # Check image uploaded
    if "image" not in request.files:

        flash("Please upload an image.", "warning")

        return redirect(url_for("image"))

    image = request.files["image"]

    # Empty filename
    if image.filename == "":

        flash("No image selected.", "warning")

        return redirect(url_for("image"))

    # File validation
    if not allowed_file(image.filename):

        flash(
            "Only JPG, JPEG and PNG images are supported.",
            "danger"
        )

        return redirect(url_for("image"))

    safe_filename = secure_filename(image.filename or "")
    file_extension = Path(safe_filename).suffix.lower()
    if file_extension not in {".jpg", ".jpeg", ".png"}:
        flash("The selected image has an invalid filename.", "warning")
        return redirect(url_for("image"))

    image_bytes = image.stream.read(app.config["MAX_UPLOAD_BYTES"] + 1)
    if len(image_bytes) > app.config["MAX_UPLOAD_BYTES"]:
        max_upload_mb = app.config["MAX_UPLOAD_BYTES"] / (1024 * 1024)
        flash(f"The image exceeds the {max_upload_mb:g} MB upload limit.", "danger")
        return redirect(url_for("image"))

    signed_original = None
    signed_processed = None
    content_type = "image/png" if file_extension == ".png" else "image/jpeg"

    image_id = uuid4().hex
    analytics_image_name = f"{image_id}_{safe_filename}"
    try:
        service = DetectionService(
            app.config["IMAGE_CONFIDENCE_THRESHOLD"],
            app.config["IMAGE_INFERENCE_SIZE"],
            app.config["IMAGE_NMS_IOU"],
            detector=detect_image,
            valid_detections=get_valid_detections,
        )
        results, detections, processed_bytes = service.detect_bytes(image_bytes)
    except InvalidImageError as error:
        flash(str(error), "warning")
        return redirect(url_for("image"))
    except (ImageDetectionError, FileNotFoundError, OSError, RuntimeError):
        app.logger.exception("YOLO image detection failed for %s", safe_filename)
        flash(
            "Image detection could not be completed. Check the model and try again.",
            "danger",
        )
        return redirect(url_for("image"))

    counts = dict(Counter(detection["class_name"] for detection in detections))
    total = sum(counts.values())
    detection_source = getattr(results[0], "detection_source", "yolo11l")
    detection_message = getattr(results[0], "detection_message", None)
    local_image_storage = _image_storage_service()
    local_run_created = False

    try:
        local_run_created = local_image_storage.create_detection_run(
            image_id,
            session["user"]["user_id"],
            analytics_image_name,
        )
        if not local_run_created:
            raise ImageStorageError("The detection ID is already in use.")
        local_image_storage.save_image(
            session["user"]["user_id"],
            image_bytes,
            safe_filename,
            content_type,
            "upload",
            detection_id=image_id,
            image_variant="original",
        )
        local_image_storage.save_image(
            session["user"]["user_id"],
            processed_bytes,
            f"{Path(safe_filename).stem}-annotated.jpg",
            "image/jpeg",
            "upload",
            detection_id=image_id,
            image_variant="processed",
        )
        signed_original = url_for(
            "detection_image",
            image_id=image_id,
            image_type="original",
        )
        signed_processed = url_for(
            "detection_image",
            image_id=image_id,
            image_type="processed",
        )
    except (ImageStorageError, sqlite3.Error):
        app.logger.exception("Could not save image detection BLOBs")
        if local_run_created:
            try:
                local_image_storage.delete_detection_run(
                    image_id,
                    session["user"]["user_id"],
                )
            except sqlite3.Error:
                app.logger.exception(
                    "Could not roll back image detection BLOBs for %s",
                    image_id,
                )
        flash("The image could not be saved. Please try another file.", "danger")
        return redirect(url_for("image"))

    try:
        with sqlite3.connect(app.config["ANALYTICS_DATABASE"]) as conn:
            for key, value in counts.items():
                conn.execute(
                    "INSERT INTO detections(user_id,image_name,object_name,object_count,total_objects) VALUES(?,?,?,?,?)",
                    (session["user"]["user_id"], analytics_image_name, key, value, total),
                )
    except sqlite3.Error:
        app.logger.exception(
            "Could not save detection analytics for image %s", safe_filename
        )
        if local_run_created:
            try:
                local_image_storage.delete_detection_run(
                    image_id,
                    session["user"]["user_id"],
                )
            except sqlite3.Error:
                app.logger.exception(
                    "Could not roll back image detection BLOBs for %s",
                    image_id,
                )
        flash("The detection completed, but its report could not be saved.", "danger")
        return redirect(url_for("image"))

    # =====================================
    # Result Page
    # =====================================

    return render_template(

        "result.html",

        image=signed_processed,
        original_image=signed_original,
        detections=detections,

        counts=counts,

        total=total,
        detection_source=detection_source,
        detection_message=detection_message,

        user=session["user"]

    )


@app.route("/detection-images/<image_id>/<image_type>")
@login_required
def detection_image(image_id, image_type):
    if (
        not re.fullmatch(r"[a-f0-9]{32}", image_id)
        or image_type not in {"original", "processed"}
    ):
        abort(404)

    image = _image_storage_service().get_detection_image(
        session["user"]["user_id"],
        image_id,
        image_type,
    )
    if image is None:
        abort(404)
    response = send_file(
        io.BytesIO(image["image_blob"]),
        mimetype=image["mime_type"],
        download_name=image["filename"],
        conditional=True,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


# ==========================================
# LIVE CAMERA API
# ==========================================

@app.route("/camera/start", methods=["POST"])
@login_required
@same_origin_required
def start_camera_session():
    if app_environment == "production" and not request.is_secure:
        return jsonify({
            "success": False,
            "error": "Camera sessions require HTTPS in production.",
        }), 400
    if not camera_session_slots.acquire(blocking=False):
        return jsonify({
            "success": False,
            "error": "The server has reached its active camera-session limit. Try again later.",
        }), 429
    try:
        user_id = session["user"]["user_id"]
        camera_session = _start_camera_session(user_id)
    except RuntimeError as error:
        camera_session_slots.release()
        return jsonify({"success": False, "error": str(error)}), 409
    except Exception:
        camera_session_slots.release()
        app.logger.exception("Could not create a live camera session")
        return jsonify({
            "success": False,
            "error": "The camera session could not be saved. Please try again.",
        }), 500

    session_id = camera_session["session_id"]
    try:
        state = BrowserCameraSessionState(
            _camera_detection_callback(session_id, user_id)
        )
    except Exception as error:
        app.logger.exception(
            "Could not start browser-camera persistence for session %s",
            session_id,
        )
        try:
            _finish_cloud_camera_session(session_id, user_id, "error")
        except Exception:
            app.logger.exception(
                "Could not finalize camera session %s after initialization failure",
                session_id,
            )
        camera_session_slots.release()
        return jsonify({
            "success": False,
            "error": f"The camera session could not initialize: {error}",
        }), 503

    with camera_session_lock:
        browser_camera_sessions[session_id] = state
    session["camera_session_id"] = camera_session["session_id"]
    return jsonify({"success": True, **camera_session})


@app.route("/video_feed")
@login_required
def video_feed():
    return jsonify({
        "success": False,
        "error": "Server-attached camera streaming is no longer supported. Use the browser camera controls.",
    }), 410


@app.route("/camera/sessions/<session_id>/frame", methods=["POST"])
@login_required
@same_origin_required
def process_camera_frame(session_id):
    if app_environment == "production" and not request.is_secure:
        return jsonify({
            "success": False,
            "error": "Camera frame uploads require HTTPS in production.",
        }), 400
    user_id = session["user"]["user_id"]
    camera_session = _get_cloud_camera_session(session_id, user_id)
    if camera_session is None:
        abort(404)
    if camera_session["status"] != "running":
        return jsonify({
            "success": False,
            "error": "This camera session is no longer active.",
        }), 409
    if request.mimetype != "image/jpeg":
        return jsonify({
            "success": False,
            "error": "Camera frames must use the image/jpeg content type.",
        }), 415
    if (
        request.content_length is not None
        and request.content_length > app.config["CAMERA_FRAME_MAX_BYTES"]
    ):
        return jsonify({
            "success": False,
            "error": "The camera frame exceeds the configured size limit.",
        }), 413
    frame_bytes = request.stream.read(app.config["CAMERA_FRAME_MAX_BYTES"] + 1)
    if not frame_bytes:
        return jsonify({"success": False, "error": "The camera frame is empty."}), 400
    if len(frame_bytes) > app.config["CAMERA_FRAME_MAX_BYTES"]:
        return jsonify({
            "success": False,
            "error": "The camera frame exceeds the configured size limit.",
        }), 413

    with camera_session_lock:
        state = browser_camera_sessions.get(session_id)
    if state is None:
        return jsonify({
            "success": False,
            "error": "The camera processor is not available for this session.",
        }), 409
    with state.lock:
        processor_error = state.error or (
            str(state.persister.error)
            if state.persister.error is not None
            else None
        )
    if processor_error:
        return jsonify({"success": False, "error": processor_error}), 503
    if not state.processing_lock.acquire(blocking=False):
        response = jsonify({
            "success": False,
            "error": "A camera frame is already being processed for this session.",
        })
        response.headers["Retry-After"] = "1"
        return response, 429

    acquired_inference_slot = False
    try:
        now = time.monotonic()
        with state.lock:
            elapsed = now - state.last_frame_at
            if (
                state.last_frame_at
                and elapsed < app.config["CAMERA_FRAME_INTERVAL_SECONDS"]
            ):
                response = jsonify({
                    "success": False,
                    "error": "Camera frames are arriving too quickly.",
                })
                response.headers["Retry-After"] = str(
                    max(
                        1,
                        math.ceil(
                            app.config["CAMERA_FRAME_INTERVAL_SECONDS"] - elapsed
                        ),
                    )
                )
                return response, 429
            state.last_frame_at = now

        acquired_inference_slot = camera_inference_slots.acquire(
            timeout=app.config["CAMERA_INFERENCE_SLOT_TIMEOUT_SECONDS"]
        )
        if not acquired_inference_slot:
            response = jsonify({
                "success": False,
                "error": "Inference capacity is busy. Retry the frame shortly.",
            })
            response.headers["Retry-After"] = "1"
            return response, 429

        inference_started = time.perf_counter()
        try:
            annotated_frame, detections = detect_camera_frame(
                frame_bytes,
                confidence=app.config["CAMERA_CONFIDENCE_THRESHOLD"],
                image_size=app.config["CAMERA_INFERENCE_IMAGE_SIZE"],
                max_dimension=app.config["CAMERA_FRAME_MAX_DIMENSION"],
            )
        except InvalidImageError as error:
            return jsonify({"success": False, "error": str(error)}), 400
        except ImageDetectionError as error:
            with state.lock:
                state.error = str(error)
            app.logger.exception(
                "YOLO11L failed for browser camera session %s", session_id
            )
            return jsonify({"success": False, "error": str(error)}), 503
        inference_ms = (time.perf_counter() - inference_started) * 1000
        captured_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        try:
            state.persister(annotated_frame, detections, captured_at)
        except Exception as error:
            with state.lock:
                state.error = str(error)
            app.logger.exception(
                "Could not queue camera detections for session %s", session_id
            )
            return jsonify({
                "success": False,
                "error": f"Camera detection results could not be saved: {error}",
            }), 503

        height, width = annotated_frame.shape[:2]
        objects = dict(Counter(
            str(detection["class_name"]) for detection in detections
        ))
        with state.lock:
            previous_inference_at = state.last_inference_at
            state.frame_count += 1
            state.inference_ms = inference_ms
            state.inference_fps = (
                1.0 / (now - previous_inference_at)
                if previous_inference_at and now > previous_inference_at
                else 0.0
            )
            state.last_inference_at = now
            state.latest_counts = objects
            model_loaded = get_live_status()["model_loaded"]
            inference_fps = state.inference_fps
        return jsonify({
            "success": True,
            "status": "running",
            "model_loaded": model_loaded,
            "inference_ms": round(inference_ms, 2),
            "fps": round(inference_fps, 2),
            "frame_width": width,
            "frame_height": height,
            "total": sum(objects.values()),
            "objects": objects,
            "detections": detections,
        })
    except Exception as error:
        with state.lock:
            state.error = str(error)
        app.logger.exception(
            "Browser camera frame processing failed for session %s", session_id
        )
        return jsonify({
            "success": False,
            "error": f"Camera frame processing failed: {error}",
        }), 500
    finally:
        if acquired_inference_slot:
            camera_inference_slots.release()
        state.processing_lock.release()


@app.route("/counts")
@login_required
def counts():
    session_id = session.get("camera_session_id")
    camera_session = (
        _get_cloud_camera_session(session_id, session["user"]["user_id"])
        if isinstance(session_id, str)
        else None
    )
    if camera_session is None:
        return jsonify({
            "success": True,
            "status": "idle",
            "running": False,
            "fps": 0.0,
            "inference_ms": 0.0,
            "error": None,
            "model_loaded": get_live_status()["model_loaded"],
            "total": 0,
            "objects": {},
            "session_id": None,
        })

    with camera_session_lock:
        state = browser_camera_sessions.get(session_id)
    if state is None:
        status = (
            "error" if camera_session["status"] == "running"
            else camera_session["status"]
        )
        error = (
            "The camera processor is not available for this session."
            if status == "error"
            else None
        )
        objects = {}
        fps = 0.0
        inference_ms = 0.0
        model_loaded = get_live_status()["model_loaded"]
    else:
        with state.lock:
            error = state.error or (
                str(state.persister.error)
                if state.persister.error is not None
                else None
            )
            objects = dict(state.latest_counts)
            fps = state.inference_fps
            inference_ms = state.inference_ms
            model_loaded = get_live_status()["model_loaded"]
            status = (
                "error" if error
                else "running" if state.frame_count
                else "starting"
            )
        if camera_session["status"] != "running":
            status = camera_session["status"]
    running = status in {"starting", "running"} and error is None
    return jsonify({
        "success": True,
        "status": status,
        "running": running,
        "fps": round(fps, 2),
        "inference_ms": round(inference_ms, 2),
        "error": error,
        "model_loaded": model_loaded,
        "total": sum(objects.values()),
        "objects": objects,
        "session_id": session_id,
    })


@app.route("/stop_camera", methods=["POST"])
@login_required
@same_origin_required
def stop_camera():
    data = request.get_json(silent=True) or {}
    session_id = data.get("session_id") or session.get("camera_session_id")
    if not session_id:
        return jsonify({"success": True, "status": "idle"})
    if not isinstance(session_id, str):
        return jsonify({"success": False, "error": "Invalid camera session ID."}), 400

    user_id = session["user"]["user_id"]
    camera_session = _get_cloud_camera_session(session_id, user_id)
    if camera_session is None:
        return jsonify({"success": False, "error": "Camera session not found."}), 404
    try:
        camera_session, warning = _finalize_browser_camera_session(
            session_id,
            user_id,
        )
    except Exception as error:
        app.logger.exception(
            "Could not finalize browser camera session %s", session_id
        )
        return jsonify({
            "success": False,
            "status": camera_session["status"],
            "session_id": session_id,
            "error": f"Camera session finalization failed: {error}",
        }), 503

    if session.get("camera_session_id") == session_id:
        session.pop("camera_session_id", None)
    if warning:
        flash(warning, "warning")
    return jsonify({
        "success": True,
        "status": camera_session["status"] if camera_session else "unknown",
        "session_id": session_id,
        "report_url": url_for("camera_report_detail", session_id=session_id),
        "warning": warning,
    })

# ==========================================
# Verify Firebase Login
# ==========================================
@app.route("/verify_token", methods=["POST"])
@same_origin_required
def verify_google_login():

    data = request.get_json()

    if not data:
        return jsonify({
            "success": False,
            "message": "No Data"
        }), 400

    id_token = data.get("idToken")

    if not id_token:
        return jsonify({
            "success": False,
            "message": "Missing Token"
        }), 400

    try:
        decoded = verify_token(id_token)
        uid = decoded["uid"]
        if not isinstance(uid, str) or not uid.strip():
            raise ValueError("The Firebase token did not contain a valid subject.")
        uid = uid.strip()
        role_added = ensure_authenticated_role(uid)
        profile_id = get_or_create_profile_id(
            uid,
            db_path=app.config["DATABASE"],
        )
        session["user"] = {
            "uid": uid,
            "profile_id": profile_id,
            "user_id": uid,
            "email": decoded.get("email"),
            "name": decoded.get("name", "User"),
            "picture": decoded.get("picture", ""),
            "firebase_authenticated": True,
            "auth_expires_at": decoded.get("exp"),
        }
        session.permanent = True
        return jsonify({
            "success": True,
            "redirect": "/dashboard",
            "refreshToken": role_added,
        })
    except ValueError as error:
        return jsonify({
            "success": False,
            "message": str(error),
        }), 401
    except Exception:
        app.logger.warning("Firebase ID token verification failed.")
        return jsonify({
            "success": False,
            "message": "Invalid or expired Firebase authentication token.",
        }), 401


@app.route("/api/supabase-config")
@login_required
@same_origin_required
def supabase_config():
    db_config = load_database_config()
    storage_config = load_storage_config()
    return jsonify({
        "url": db_config.supabase_url,
        "anonKey": db_config.supabase_anon_key,
        "cloudEnabled": storage_config.enabled,
    })
# ==========================================
# Current User API
# ==========================================
@app.route("/current_user")
@login_required
def current_user():

    return jsonify(

        session["user"]

    )

# ==========================================
# Profile Page
# ==========================================

@app.route("/profile")
@login_required
def profile():

    if "profile_id" not in session["user"]:
        session["user"]["profile_id"] = get_or_create_profile_id(
            session["user"]["uid"],
            db_path=app.config["DATABASE"],
        )

    return render_template(

        "profile.html",

        user=session["user"]

    )
# ==========================================
# Logout
# ==========================================
@app.route("/logout", methods=["POST"])
@login_required
@same_origin_required
def logout():
    finalization_failed = False
    camera_session_id = session.get("camera_session_id")
    warning = None
    if isinstance(camera_session_id, str):
        try:
            _, warning = _finalize_browser_camera_session(
                camera_session_id,
                session["user"]["user_id"],
            )
        except Exception:
            app.logger.exception(
                "Could not finalize camera session %s during logout",
                camera_session_id,
            )
            finalization_failed = True

    session.clear()

    flash(
        "Logged Out Successfully",
        "success"
    )
    if finalization_failed:
        flash(
            "The camera stopped, but its report could not be finalized. "
            "It will be marked interrupted when Flask next starts.",
            "warning",
        )
    elif warning:
        flash(warning, "warning")

    return redirect(url_for("login"))



# ==========================================
# 404 Page
# ==========================================
@app.errorhandler(404)
def page_not_found(e):

    return render_template(

        "404.html"

    ),404


@app.errorhandler(413)
def request_too_large(_error):
    max_upload_mb = app.config["MAX_UPLOAD_BYTES"] / (1024 * 1024)
    flash(
        f"The request exceeds the {max_upload_mb:g} MB upload limit.",
        "danger",
    )
    return redirect(url_for("image"))


# ==========================================
# 500 Page
# ==========================================
@app.errorhandler(500)
def internal_error(e):

    return render_template(

        "500.html"

    ),500


# ==========================================
# Run Flask
# ==========================================
if __name__ == "__main__":

    app.run(

        host="0.0.0.0",

        port=5000,

        debug=os.getenv("FLASK_DEBUG", "false").lower() == "true"

    )
