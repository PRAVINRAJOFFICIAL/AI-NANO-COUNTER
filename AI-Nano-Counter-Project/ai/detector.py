"""YOLO inference and safe webcam lifecycle helpers."""

from __future__ import annotations

import threading
import time
import logging
import sys
import traceback
from io import BytesIO
from collections.abc import Generator, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PIL import Image, UnidentifiedImageError
from ultralytics import YOLO


logger = logging.getLogger(__name__)
PROJECT_DIR = Path(__file__).resolve().parents[1]
MODEL_PATH = PROJECT_DIR / "yolo11l.pt"
model: YOLO | None = None
model_lock = threading.Lock()

camera: cv2.VideoCapture | None = None
live_counts: dict[str, int] = {}
camera_lock = threading.RLock()
camera_processing_lock = threading.Lock()
camera_release_lock = threading.Lock()
camera_state = "idle"
camera_fps = 0.0
camera_capture_fps = 0.0
camera_inference_ms = 0.0
camera_render_encode_ms = 0.0
camera_frame_age_ms = 0.0
camera_persistence_ms = 0.0
camera_persistence_enqueue_ms = 0.0
camera_persistence_queue_depth = 0
camera_dropped_frames = 0
camera_display_fps = 0.0
camera_error: str | None = None
camera_stop_event = threading.Event()
frame_condition = threading.Condition()
latest_frame: np.ndarray | None = None
latest_frame_sequence = 0
latest_frame_timestamp = ""
latest_frame_monotonic = 0.0
latest_processed_frame_sequence = 0
latest_jpeg: bytes | None = None
latest_jpeg_sequence = 0
latest_display_detections: list[dict[str, object]] = []
capture_thread: threading.Thread | None = None
inference_thread: threading.Thread | None = None
camera_on_detection: Callable[..., None] | None = None
tracking_available = True
inference_interval_seconds = 0.2
jpeg_quality = 78
confidence_threshold = 0.55
inference_image_size = 480
display_interval_seconds = 0.1


class InvalidImageError(ValueError):
    """Raised when an uploaded file cannot be decoded as an image."""


class ImageDetectionError(RuntimeError):
    """Raised when YOLO cannot produce a result for a valid image."""


class CameraShutdownIncompleteError(RuntimeError):
    """Raised when a camera worker remains alive after a bounded shutdown."""


def _get_model() -> YOLO:
    global model
    with model_lock:
        if model is not None:
            return model
        if not MODEL_PATH.is_file():
            raise FileNotFoundError(
                f"Required YOLO11L model was not found: {MODEL_PATH}"
            )
        try:
            model = YOLO(str(MODEL_PATH))
        except Exception as error:
            raise RuntimeError(
                f"Unable to load YOLO11L model at {MODEL_PATH}: {error}"
            ) from error
        return model


def configure_camera_stream(
    inference_interval: float,
    quality: int,
    confidence: float = 0.55,
    image_size: int = 480,
    display_fps: float = 10.0,
) -> None:
    global inference_interval_seconds, jpeg_quality, confidence_threshold
    global inference_image_size, display_interval_seconds
    if (
        not np.isfinite(inference_interval)
        or inference_interval <= 0
        or not 1 <= quality <= 100
        or not np.isfinite(confidence)
        or not 0 < confidence <= 1
        or image_size not in {480, 640, 960}
        or not np.isfinite(display_fps)
        or display_fps <= 0
    ):
        raise ValueError("Invalid camera inference interval or JPEG quality.")
    with camera_lock:
        if camera is not None:
            raise RuntimeError("Cannot change camera settings during an active session.")
        inference_interval_seconds = inference_interval
        jpeg_quality = quality
        confidence_threshold = confidence
        inference_image_size = image_size
        display_interval_seconds = 1 / display_fps


def mark_camera_starting() -> None:
    """Clear the prior session's error before the new stream is opened."""
    global camera_state, camera_error, live_counts, camera_fps
    global camera_capture_fps, camera_inference_ms, camera_render_encode_ms
    global camera_frame_age_ms, camera_persistence_ms
    global camera_persistence_enqueue_ms, camera_persistence_queue_depth
    global camera_dropped_frames, camera_display_fps
    with camera_lock:
        camera_state = "starting"
        camera_error = None
        live_counts = {}
        camera_fps = 0.0
        camera_capture_fps = 0.0
        camera_inference_ms = 0.0
        camera_render_encode_ms = 0.0
        camera_frame_age_ms = 0.0
        camera_persistence_ms = 0.0
        camera_persistence_enqueue_ms = 0.0
        camera_persistence_queue_depth = 0
        camera_dropped_frames = 0
        camera_display_fps = 0.0


def camera_stream_is_active() -> bool:
    """Return whether a device or camera worker currently owns the stream."""
    with camera_lock:
        return camera is not None or any(
            worker is not None and worker.is_alive()
            for worker in (capture_thread, inference_thread)
        )


def detect_image(
    image_path: str | Path | bytes,
    output_path: str | Path | None = None,
    confidence: float = 0.55,
    image_size: int = 1280,
    nms_iou: float = 0.45,
    save_output: bool = True,
):
    """Run YOLO11L on a decoded image and save its annotated result."""
    if not np.isfinite(confidence) or not 0 < confidence <= 1:
        raise ValueError("Image confidence must be greater than 0 and at most 1.")
    if image_size not in {960, 1280, 1536}:
        raise ValueError("Image inference size must be 960, 1280, or 1536.")
    if not np.isfinite(nms_iou) or not 0 < nms_iou < 1:
        raise ValueError("Image NMS IoU must be greater than 0 and less than 1.")

    try:
        encoded_image = (
            np.frombuffer(image_path, dtype=np.uint8)
            if isinstance(image_path, bytes)
            else np.fromfile(Path(image_path), dtype=np.uint8)
        )
        image = cv2.imdecode(encoded_image, cv2.IMREAD_COLOR)
    except (OSError, cv2.error, TypeError) as error:
        raise InvalidImageError(
            "The uploaded file could not be read as an image."
        ) from error
    if image is None or image.size == 0:
        raise InvalidImageError(
            "The uploaded file is corrupted or is not a supported image."
        )

    with camera_processing_lock:
        try:
            results = _get_model().predict(
                source=image,
                conf=confidence,
                iou=nms_iou,
                imgsz=image_size,
                max_det=1000,
                augment=False,
                agnostic_nms=False,
                save=False,
                verbose=False,
            )
        except Exception as error:
            raise ImageDetectionError(
                f"YOLO11L could not analyze this image: {error}"
            ) from error
    if not results:
        raise ImageDetectionError("YOLO11L returned no image result.")

    yolo_detections = get_valid_detections(results[0], confidence)
    try:
        tomato_detections, tomato_image = _detect_tomato_color_regions(image)
    except cv2.error as error:
        raise ImageDetectionError(
            f"OpenCV could not evaluate tomato-colored regions: {error}"
        ) from error
    structural_yolo_labels = {
        "person",
        "bus",
        "chair",
        "car",
        "truck",
        "motorcycle",
        "bicycle",
        "bottle",
        "cup",
        "bowl",
        "dining table",
    }
    preserve_structural_yolo = any(
        detection["class_name"] in structural_yolo_labels
        for detection in yolo_detections
    )
    if tomato_image and not preserve_structural_yolo:
        results[0].tomato_fallback_detections = tomato_detections
        results[0].detection_source = "opencv_tomato_fallback"
        if tomato_detections:
            region_label = "region" if len(tomato_detections) == 1 else "regions"
            results[0].detection_message = (
                f"OpenCV segmented {len(tomato_detections)} tomato-shaped color "
                f"{region_label}. Touching or overlapping tomatoes may merge into one "
                "region or be missed, so this heuristic count may be incomplete."
            )
        else:
            results[0].detection_message = (
                "This image has tomato-like color and background cues, but OpenCV "
                "could not isolate reliable tomato-shaped regions. No count was "
                "estimated; touching or overlapping fruit may need manual review."
            )
    elif not yolo_detections:
        results[0].detection_message = (
            "YOLO11L found no objects above the confidence cutoff, and the "
            "tomato color fallback could not identify a suitable tomato image. "
            "No count was estimated."
        )

    try:
        fallback_detections = getattr(
            results[0],
            "tomato_fallback_detections",
            None,
        )
        if fallback_detections is None:
            annotated = results[0].plot(conf=True, labels=True, boxes=True)
        else:
            annotated = image.copy()
        image_height, image_width = image.shape[:2]
        line_thickness = max(1, round(max(image_height, image_width) / 1600))
        font_scale = max(0.35, max(image_height, image_width) / 1800)
        for detection in fallback_detections or []:
            x1, y1, x2, y2 = (
                int(round(value)) for value in detection["bbox"]
            )
            label_y = y1 - round(8 * font_scale)
            if label_y < round(20 * font_scale):
                label_y = min(
                    image_height - round(4 * font_scale),
                    y1 + round(30 * font_scale),
                )
            cv2.rectangle(
                annotated,
                (x1, y1),
                (x2, y2),
                (0, 180, 0),
                line_thickness,
            )
            cv2.putText(
                annotated,
                "Tomato",
                (x1, label_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                font_scale,
                (0, 120, 0),
                line_thickness,
                cv2.LINE_AA,
            )
        if save_output:
            if output_path is None:
                output_path = PROJECT_DIR / "static" / "output" / "result.jpg"
            output_path = Path(output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            if not cv2.imwrite(str(output_path), annotated):
                raise OSError(
                    f"OpenCV could not save the annotated image: {output_path}"
                )
        else:
            encoded, output_bytes = cv2.imencode(".jpg", annotated)
            if not encoded:
                raise OSError("OpenCV could not encode the annotated image.")
            results[0].annotated_image_bytes = output_bytes.tobytes()
    except cv2.error as error:
        raise OSError(f"OpenCV could not process the annotated image: {error}") from error
    return results


def _detect_tomato_color_regions(
    image: np.ndarray,
) -> tuple[list[dict[str, object]], bool]:
    """Find tomato-like regions on a neutral backdrop and flag matching images."""
    height, width = image.shape[:2]
    image_area = height * width
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)

    light_neutral_background = cv2.inRange(
        hsv,
        np.array([0, 0, 205], dtype=np.uint8),
        np.array([180, 55, 255], dtype=np.uint8),
    )
    dark_neutral_background = cv2.inRange(
        hsv,
        np.array([0, 0, 0], dtype=np.uint8),
        np.array([180, 100, 65], dtype=np.uint8),
    )

    lower_red = cv2.inRange(
        hsv,
        np.array([0, 70, 45], dtype=np.uint8),
        np.array([12, 255, 255], dtype=np.uint8),
    )
    upper_red = cv2.inRange(
        hsv,
        np.array([168, 70, 45], dtype=np.uint8),
        np.array([180, 255, 255], dtype=np.uint8),
    )
    red_mask = cv2.bitwise_or(lower_red, upper_red)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    red_mask = cv2.morphologyEx(red_mask, cv2.MORPH_OPEN, kernel)
    red_mask = cv2.morphologyEx(
        red_mask,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)),
    )

    green_mask = cv2.inRange(
        hsv,
        np.array([30, 45, 35], dtype=np.uint8),
        np.array([95, 255, 255], dtype=np.uint8),
    )
    light_fraction = cv2.countNonZero(light_neutral_background) / image_area
    dark_fraction = cv2.countNonZero(dark_neutral_background) / image_area
    red_fraction = cv2.countNonZero(red_mask) / image_area
    green_fraction = cv2.countNonZero(green_mask) / image_area
    tomato_image = (
        (light_fraction >= 0.60 or dark_fraction >= 0.45)
        and 0.01 <= red_fraction <= 0.65
        and green_fraction >= 0.005
    )
    if not tomato_image:
        return [], False

    contours, _ = cv2.findContours(
        red_mask,
        cv2.RETR_EXTERNAL,
        cv2.CHAIN_APPROX_SIMPLE,
    )
    minimum_area = max(25, image_area * 0.0005)
    maximum_area = image_area * 0.18
    minimum_dimension = max(12, min(height, width) * 0.12)
    candidates: list[tuple[float, list[float]]] = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if not minimum_area <= area <= maximum_area:
            continue

        x, y, box_width, box_height = cv2.boundingRect(contour)
        if (
            box_width < minimum_dimension
            or box_height < minimum_dimension
        ):
            continue
        aspect_ratio = box_width / box_height
        if not 0.75 <= aspect_ratio <= 1.35:
            continue
        perimeter = cv2.arcLength(contour, True)
        if perimeter <= 0:
            continue
        circularity = 4 * np.pi * area / (perimeter * perimeter)
        fill_ratio = area / (box_width * box_height)
        if circularity < 0.40 or fill_ratio < 0.50:
            continue

        cap_x1 = max(0, x - int(box_width * 0.15))
        cap_x2 = min(width, x + box_width + int(box_width * 0.15))
        cap_y1 = max(0, y - int(box_height * 0.40))
        cap_y2 = min(height, y + int(box_height * 0.20))
        if cv2.countNonZero(green_mask[cap_y1:cap_y2, cap_x1:cap_x2]) < 3:
            continue

        pad_x = int(box_width * 0.08)
        pad_y = int(box_height * 0.25)
        candidates.append((
            area,
            [
                float(max(0, x - pad_x)),
                float(max(0, y - pad_y)),
                float(min(width, x + box_width + pad_x)),
                float(min(height, y + box_height)),
            ],
        ))

    detections: list[dict[str, object]] = []
    for _, bbox in sorted(
        candidates,
        key=lambda candidate: candidate[0],
        reverse=True,
    ):
        x1, y1, x2, y2 = bbox
        duplicate = False
        for detection in detections:
            dx1, dy1, dx2, dy2 = detection["bbox"]
            intersection = max(0, min(x2, dx2) - max(x1, dx1)) * max(
                0,
                min(y2, dy2) - max(y1, dy1),
            )
            union = (x2 - x1) * (y2 - y1) + (dx2 - dx1) * (dy2 - dy1) - intersection
            if union > 0 and intersection / union > 0.50:
                duplicate = True
                break
        if not duplicate:
            detections.append({
                "class_name": "Tomato",
                "confidence": None,
                "bbox": bbox,
                "source": "opencv_color_segmentation",
            })

    detections = sorted(
        detections,
        key=lambda detection: (
            detection["bbox"][1],
            detection["bbox"][0],
        ),
    )
    return detections, True


def deduplicate_detections(
    detections: list[dict[str, object]],
    iou_threshold: float = 0.85,
) -> list[dict[str, object]]:
    """Remove near-identical boxes from the same class before counting."""
    deduplicated: list[dict[str, object]] = []
    for candidate in sorted(
        detections,
        key=lambda detection: (
            float(detection.get("confidence") or 0.0),
            float(detection["bbox"][2] - detection["bbox"][0])
            * float(detection["bbox"][3] - detection["bbox"][1]),
        ),
        reverse=True,
    ):
        candidate_bbox = candidate["bbox"]
        cx1, cy1, cx2, cy2 = candidate_bbox
        duplicate = False
        for accepted in deduplicated:
            if accepted["class_name"] != candidate["class_name"]:
                continue
            ax1, ay1, ax2, ay2 = accepted["bbox"]
            intersection = max(0.0, min(cx2, ax2) - max(cx1, ax1)) * max(
                0.0,
                min(cy2, ay2) - max(cy1, ay1),
            )
            candidate_area = max(0.0, cx2 - cx1) * max(0.0, cy2 - cy1)
            accepted_area = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
            union = candidate_area + accepted_area - intersection
            iou = intersection / union if union > 0 else 0.0
            if iou >= iou_threshold:
                duplicate = True
                break
        if not duplicate:
            deduplicated.append(candidate)
    return deduplicated


def get_valid_detections(result, confidence: float) -> list[dict[str, object]]:
    """Return finite, labeled YOLO boxes that satisfy the image confidence cutoff."""
    tomato_detections = getattr(result, "tomato_fallback_detections", None)
    if tomato_detections is not None:
        return tomato_detections

    names = result.names
    boxes = getattr(result, "boxes", None)
    if boxes is None:
        return []

    detections = []
    for box in boxes:
        if box.conf is None or box.cls is None or box.xyxy is None:
            continue
        score = float(box.conf[0])
        class_id = int(box.cls[0])
        coordinates = [float(value) for value in box.xyxy[0].tolist()]
        if (
            not np.isfinite(score)
            or score < confidence
            or not np.isfinite(coordinates).all()
            or len(coordinates) != 4
        ):
            continue
        x1, y1, x2, y2 = coordinates
        if x2 <= x1 or y2 <= y1:
            continue

        if isinstance(names, Mapping):
            raw_label = names.get(class_id)
        elif 0 <= class_id < len(names):
            raw_label = names[class_id]
        else:
            raw_label = None
        if not isinstance(raw_label, str) or not raw_label.strip():
            continue
        label = " ".join(raw_label.replace("_", " ").casefold().split())
        detections.append({
            "class_name": label,
            "class_id": class_id,
            "confidence": score,
            "bbox": coordinates,
        })
    return deduplicate_detections(detections)


def detect_camera_frame(
    jpeg_bytes: bytes,
    confidence: float,
    image_size: int,
    max_dimension: int,
) -> tuple[np.ndarray, list[dict[str, object]]]:
    """Run YOLO11L on one bounded JPEG frame supplied by a browser."""
    if not jpeg_bytes:
        raise InvalidImageError("The camera frame is empty.")
    if not np.isfinite(confidence) or not 0 < confidence <= 1:
        raise ValueError("Camera confidence must be greater than 0 and at most 1.")
    if image_size not in {480, 640, 960}:
        raise ValueError("Camera inference size must be 480, 640, or 960.")
    if max_dimension < 1:
        raise ValueError("Camera frame dimension limit must be greater than zero.")

    try:
        with Image.open(BytesIO(jpeg_bytes)) as source:
            if source.format != "JPEG":
                raise InvalidImageError("Camera frames must be JPEG images.")
            width, height = source.size
            if width > max_dimension or height > max_dimension:
                raise InvalidImageError(
                    f"Camera frame dimensions must not exceed {max_dimension}px."
                )
            source.verify()
        frame = cv2.imdecode(
            np.frombuffer(jpeg_bytes, dtype=np.uint8),
            cv2.IMREAD_COLOR,
        )
    except InvalidImageError:
        raise
    except (
        OSError,
        ValueError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        cv2.error,
    ) as error:
        raise InvalidImageError("The camera frame is not a valid JPEG image.") from error
    if frame is None or frame.size == 0:
        raise InvalidImageError("The camera frame could not be decoded.")

    with camera_processing_lock:
        try:
            results = _get_model().predict(
                source=frame,
                conf=confidence,
                iou=0.45,
                imgsz=image_size,
                max_det=1000,
                augment=False,
                agnostic_nms=False,
                save=False,
                verbose=False,
            )
        except Exception as error:
            raise ImageDetectionError(
                f"YOLO11L could not analyze this camera frame: {error}"
            ) from error
    if not results:
        raise ImageDetectionError("YOLO11L returned no camera-frame result.")

    detections = get_valid_detections(results[0], confidence)
    try:
        annotated = _draw_latest_detections(frame, detections)
    except cv2.error as error:
        raise ImageDetectionError(
            f"OpenCV could not annotate the camera frame: {error}"
        ) from error
    return annotated, detections


def _open_camera() -> cv2.VideoCapture:
    """Open the physical webcam only when the stream endpoint is requested."""
    global camera, camera_error, camera_fps, camera_state, live_counts
    global camera_capture_fps, camera_inference_ms, camera_render_encode_ms
    global camera_frame_age_ms, camera_persistence_ms
    global camera_persistence_enqueue_ms, camera_persistence_queue_depth
    global camera_dropped_frames, camera_display_fps
    global capture_thread, inference_thread
    with camera_lock:
        if any(
            worker is not None and worker.is_alive()
            for worker in (capture_thread, inference_thread)
        ):
            raise RuntimeError("A previous camera worker is still shutting down.")
        if camera is not None and camera.isOpened():
            return camera
        if camera is not None:
            camera.release()
            camera = None
        try:
            camera = cv2.VideoCapture(0)
        except cv2.error as error:
            camera = None
            camera_state = "error"
            camera_error = f"Unable to access webcam: {error}"
            raise RuntimeError(camera_error) from error
        if not camera.isOpened():
            camera.release()
            camera = None
            camera_state = "error"
            camera_error = (
                "Unable to open webcam at camera index 0. Check camera permission, "
                "connection, and whether another application is using it."
            )
            raise RuntimeError(camera_error)
        camera.set(cv2.CAP_PROP_FRAME_WIDTH, 960)
        camera.set(cv2.CAP_PROP_FRAME_HEIGHT, 540)
        camera.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        camera_state = "starting"
        camera_fps = 0.0
        camera_capture_fps = 0.0
        camera_inference_ms = 0.0
        camera_render_encode_ms = 0.0
        camera_frame_age_ms = 0.0
        camera_persistence_ms = 0.0
        camera_persistence_enqueue_ms = 0.0
        camera_persistence_queue_depth = 0
        camera_dropped_frames = 0
        camera_display_fps = 0.0
        camera_error = None
        live_counts = {}
        return camera


def prepare_camera_stream() -> tuple[cv2.VideoCapture, np.ndarray]:
    """Load the model, open the webcam, and verify an initial frame."""
    global camera_error, camera_state
    try:
        active_model = _get_model()
        predictor = getattr(active_model, "predictor", None)
        for tracker in getattr(predictor, "trackers", []):
            tracker.reset()
        active_camera = _open_camera()
        with camera_lock:
            success, frame = active_camera.read()
        if not success or frame is None:
            raise RuntimeError(
                "The webcam opened but did not return a frame. Check camera "
                "permission and close other apps using the webcam."
            )
        return active_camera, frame
    except Exception as error:
        release_camera()
        with camera_lock:
            camera_state = "error"
            camera_error = str(error)
        raise RuntimeError(str(error)) from error


def _mjpeg_part(frame: np.ndarray) -> bytes:
    encoded, buffer = cv2.imencode(".jpg", frame)
    if not encoded:
        raise RuntimeError("OpenCV could not encode a webcam frame as JPEG.")
    return (
        b"--frame\r\n"
        b"Content-Type: image/jpeg\r\n"
        b"\r\n"
        + buffer.tobytes()
        + b"\r\n"
    )


def _error_frame(message: str) -> np.ndarray:
    frame = np.zeros((360, 800, 3), dtype=np.uint8)
    cv2.putText(
        frame,
        "CAMERA STREAM ERROR",
        (24, 70),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.9,
        (80, 190, 255),
        2,
    )
    for index, line in enumerate(
        [message[offset:offset + 72] for offset in range(0, min(len(message), 216), 72)]
    ):
        cv2.putText(
            frame,
            line,
            (24, 125 + index * 42),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (230, 230, 230),
            1,
        )
    return frame


def _draw_latest_detections(
    frame: np.ndarray,
    detections: list[dict[str, object]],
) -> np.ndarray:
    annotated = frame.copy()
    height, width = annotated.shape[:2]
    for detection in detections:
        x1, y1, x2, y2 = (
            int(round(value)) for value in detection["bbox"]
        )
        x1 = min(max(x1, 0), width - 1)
        y1 = min(max(y1, 0), height - 1)
        x2 = min(max(x2, 0), width - 1)
        y2 = min(max(y2, 0), height - 1)
        if x2 <= x1 or y2 <= y1:
            continue
        cv2.rectangle(annotated, (x1, y1), (x2, y2), (0, 220, 255), 2)
        label = (
            f"{detection['class_name']} "
            f"{float(detection['confidence']) * 100:.0f}%"
        )
        cv2.putText(
            annotated,
            label,
            (x1, max(18, y1 - 7)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (0, 220, 255),
            2,
        )
    return annotated


def generate_frames(
    active_camera: cv2.VideoCapture,
    first_frame: np.ndarray,
    on_detection: Callable[..., None] | None = None,
) -> Generator[bytes, None, None]:
    """Serve the newest annotated inference result while workers handle camera IO."""
    global camera_error, camera_state, camera_stop_event
    global latest_frame, latest_frame_sequence, latest_frame_timestamp
    global latest_frame_monotonic, latest_processed_frame_sequence
    global latest_jpeg, latest_jpeg_sequence
    global latest_display_detections, camera_display_fps
    global capture_thread, inference_thread, camera_on_detection
    global inference_interval_seconds, jpeg_quality, inference_image_size
    global display_interval_seconds
    global tracking_available

    with camera_lock:
        if camera is not active_camera:
            raise RuntimeError("The requested camera is not the active device.")
        if capture_thread and capture_thread.is_alive():
            raise RuntimeError("A camera capture worker is already active.")
        camera_stop_event = threading.Event()
        camera_on_detection = on_detection
        latest_frame = first_frame.copy()
        latest_frame_sequence = 0
        latest_processed_frame_sequence = 0
        latest_frame_timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        latest_frame_monotonic = time.perf_counter()
        latest_jpeg = None
        latest_jpeg_sequence = 0
        latest_display_detections = []
        camera_display_fps = 0.0
        tracking_available = True
        camera_state = "starting"

    active_model = _get_model()
    predictor = getattr(active_model, "predictor", None)
    for tracker in getattr(predictor, "trackers", []):
        tracker.reset()

    def capture_loop() -> None:
        global camera
        global latest_frame, latest_frame_sequence, latest_frame_timestamp
        global latest_frame_monotonic, latest_processed_frame_sequence
        global camera_capture_fps, camera_display_fps
        global latest_jpeg, latest_jpeg_sequence, latest_display_detections
        global camera_error, camera_state
        previous_capture = None
        previous_display = 0.0
        try:
            while not camera_stop_event.is_set():
                try:
                    success, captured = active_camera.read()
                    if not success or captured is None:
                        if camera_stop_event.is_set():
                            break
                        raise RuntimeError(
                            "The webcam stopped returning frames. Check its connection "
                            "and camera permissions."
                        )
                    with frame_condition:
                        captured_at_monotonic = time.perf_counter()
                        latest_frame = captured
                        latest_frame_sequence += 1
                        latest_frame_timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                        latest_frame_monotonic = captured_at_monotonic
                        if previous_capture is not None:
                            camera_capture_fps = 1 / max(
                                captured_at_monotonic - previous_capture,
                                0.001,
                            )
                        previous_capture = captured_at_monotonic
                        frame_condition.notify_all()
                    if (
                        captured_at_monotonic - previous_display
                        >= display_interval_seconds
                    ):
                        with camera_lock:
                            detections = latest_display_detections.copy()
                        annotated_preview = _draw_latest_detections(captured, detections)
                        encoded, jpeg = cv2.imencode(
                            ".jpg",
                            annotated_preview,
                            [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality],
                        )
                        if not encoded:
                            raise RuntimeError("OpenCV could not encode the live preview.")
                        published_at = time.perf_counter()
                        with camera_lock:
                            if camera is not active_camera:
                                break
                            latest_jpeg = jpeg.tobytes()
                            latest_jpeg_sequence += 1
                            if previous_display:
                                camera_display_fps = 1 / max(
                                    published_at - previous_display,
                                    0.001,
                                )
                        with frame_condition:
                            frame_condition.notify_all()
                        previous_display = published_at
                except Exception as error:
                    logger.exception("Live camera frame capture failed")
                    with camera_lock:
                        camera_error = str(error)
                        camera_state = "error"
                    camera_stop_event.set()
                    with frame_condition:
                        frame_condition.notify_all()
                    return
        finally:
            try:
                active_camera.release()
            except Exception as error:
                logger.exception("Could not release the active webcam")
                with camera_lock:
                    camera_error = f"Camera release failed: {error}"
                    camera_state = "error"
            finally:
                with camera_lock:
                    if camera is active_camera:
                        camera = None

    def inference_loop() -> None:
        global camera_error, camera_fps, camera_state, live_counts
        global camera_inference_ms, camera_render_encode_ms
        global camera_frame_age_ms, camera_persistence_ms
        global camera_persistence_enqueue_ms, camera_persistence_queue_depth
        global camera_dropped_frames
        global latest_jpeg, latest_jpeg_sequence
        global latest_display_detections
        global latest_processed_frame_sequence
        global tracking_available
        previous_sequence = -1
        previous_inference_started = time.perf_counter() - inference_interval_seconds
        previous_inference_completion = None
        while not camera_stop_event.is_set():
            delay = 0.0
            with frame_condition:
                frame_condition.wait_for(
                    lambda: camera_stop_event.is_set()
                    or latest_frame_sequence != previous_sequence,
                    timeout=0.5,
                )
                if camera_stop_event.is_set():
                    break
                if latest_frame is None or latest_frame_sequence == previous_sequence:
                    continue
                elapsed = time.perf_counter() - previous_inference_started
                if elapsed < inference_interval_seconds:
                    delay = inference_interval_seconds - elapsed
            if delay and camera_stop_event.wait(delay):
                break
            try:
                processing_lock_acquired = False
                while not camera_stop_event.is_set():
                    if camera_processing_lock.acquire(timeout=0.1):
                        processing_lock_acquired = True
                        break
                if not processing_lock_acquired:
                    break
                try:
                    if camera_stop_event.is_set():
                        break
                    with frame_condition:
                        if camera_stop_event.is_set() or latest_frame is None:
                            break
                        frame = latest_frame.copy()
                        sequence = latest_frame_sequence
                        captured_at = latest_frame_timestamp
                        captured_at_monotonic = latest_frame_monotonic
                        latest_processed_frame_sequence = sequence
                    inference_started = time.perf_counter()
                    previous_inference_started = inference_started
                    if tracking_available and callable(getattr(active_model, "track", None)):
                        try:
                            result = active_model.track(
                                source=frame,
                                persist=True,
                                tracker="bytetrack.yaml",
                                conf=confidence_threshold,
                                iou=0.45,
                                imgsz=inference_image_size,
                                max_det=1000,
                                augment=False,
                                verbose=False,
                            )[0]
                        except (ImportError, OSError) as tracking_error:
                            tracking_available = False
                            logger.warning(
                                "ByteTrack dependency unavailable; falling back to YOLO prediction: %s",
                                tracking_error,
                            )
                            result = active_model.predict(
                                source=frame,
                                conf=confidence_threshold,
                                iou=0.45,
                                imgsz=inference_image_size,
                                max_det=1000,
                                augment=False,
                                verbose=False,
                            )[0]
                    else:
                        result = active_model.predict(
                            source=frame,
                            conf=confidence_threshold,
                            iou=0.45,
                            imgsz=inference_image_size,
                            max_det=1000,
                            augment=False,
                            verbose=False,
                        )[0]
                finally:
                    camera_processing_lock.release()
                if camera_stop_event.is_set():
                    break
                inference_finished = time.perf_counter()
                render_encode_started = time.perf_counter()
                frame_counts: dict[str, int] = {}
                observations: list[dict[str, object]] = []
                for box in result.boxes:
                    class_id = int(box.cls[0])
                    label = " ".join(
                        str(result.names[class_id])
                        .replace("_", " ")
                        .casefold()
                        .split()
                    )
                    confidence = getattr(box, "conf", None)
                    if confidence is None:
                        continue
                    confidence_value = float(confidence[0])
                    if (
                        not np.isfinite(confidence_value)
                        or confidence_value < confidence_threshold
                    ):
                        continue
                    coordinates = getattr(box, "xyxy", None)
                    tracking_ids = getattr(box, "id", None)
                    if coordinates is None:
                        continue
                    bbox = [float(value) for value in coordinates[0].tolist()]
                    tracking_id = (
                        str(int(tracking_ids[0]))
                        if tracking_ids is not None
                        else None
                    )
                    frame_counts[label] = frame_counts.get(label, 0) + 1
                    observations.append({
                        "class_name": label,
                        "class_id": class_id,
                        "confidence": confidence_value,
                        "bbox": bbox,
                        "tracking_id": tracking_id,
                    })
                observations = deduplicate_detections(observations, iou_threshold=0.75)
                frame_counts = {}
                for observation in observations:
                    label = str(observation["class_name"])
                    frame_counts[label] = frame_counts.get(label, 0) + 1

                annotated = _draw_latest_detections(frame, observations)

                inference_duration_ms = (inference_finished - inference_started) * 1000
                cv2.putText(
                    annotated,
                    f"Processing: {inference_duration_ms:.0f} ms  Objects: {sum(frame_counts.values())}",
                    (10, annotated.shape[0] - 18),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.65,
                    (0, 255, 255),
                    2,
                )
                encoded, jpeg = cv2.imencode(
                    ".jpg",
                    annotated,
                    [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality],
                )
                if not encoded:
                    raise RuntimeError("OpenCV could not encode the camera frame.")
                published_at = time.perf_counter()
                render_encode_ms = (published_at - render_encode_started) * 1000
                frame_age_ms = (published_at - captured_at_monotonic) * 1000
                published_processing_fps = 1 / max(
                    published_at - inference_started,
                    0.001,
                )
                with camera_lock:
                    if camera_stop_event.is_set() or camera is not active_camera:
                        break
                    live_counts = frame_counts
                    latest_display_detections = observations
                    camera_inference_ms = inference_duration_ms
                    camera_render_encode_ms = render_encode_ms
                    camera_frame_age_ms = frame_age_ms
                    camera_fps = (
                        1 / max(
                            inference_finished - previous_inference_completion,
                            0.001,
                        )
                        if previous_inference_completion is not None
                        else published_processing_fps
                    )
                    previous_inference_completion = inference_finished
                    if previous_sequence >= 0 and sequence > previous_sequence + 1:
                        camera_dropped_frames += sequence - previous_sequence - 1
                    camera_state = "running"
                    camera_error = None
                    latest_jpeg = jpeg.tobytes()
                    latest_jpeg_sequence += 1
                with frame_condition:
                    frame_condition.notify_all()
                persistence_started = time.perf_counter()
                persistence_callback = camera_on_detection
                if persistence_callback is not None:
                    persistence_callback(annotated, observations, captured_at)
                completed_at = time.perf_counter()
                camera_persistence_enqueue_ms = (
                    completed_at - persistence_started
                ) * 1000
                persistence_metrics = getattr(
                    persistence_callback,
                    "metrics",
                    None,
                )
                if isinstance(persistence_metrics, dict):
                    camera_persistence_ms = float(
                        persistence_metrics.get("write_ms", 0.0)
                    )
                    camera_persistence_queue_depth = int(
                        persistence_metrics.get("queue_depth", 0)
                    )
                previous_sequence = sequence
            except Exception as error:
                logger.exception("Live camera YOLO inference failed")
                with camera_lock:
                    camera_error = str(error)
                    camera_state = "error"
                camera_stop_event.set()
                with frame_condition:
                    frame_condition.notify_all()
                return

    capture_thread = threading.Thread(
        target=capture_loop,
        name="camera-frame-capture",
        daemon=True,
    )
    inference_thread = threading.Thread(
        target=inference_loop,
        name="camera-yolo-inference",
        daemon=True,
    )
    capture_thread.start()
    inference_thread.start()

    try:
        served_sequence = 0
        while not camera_stop_event.is_set():
            with frame_condition:
                frame_condition.wait_for(
                    lambda: camera_stop_event.is_set()
                    or latest_jpeg_sequence != served_sequence,
                    timeout=1.0,
                )
                jpeg = latest_jpeg
                served_sequence = latest_jpeg_sequence
            if jpeg is not None:
                yield (
                    b"--frame\r\nContent-Type: image/jpeg\r\n"
                    b"Cache-Control: no-store\r\n\r\n"
                    + jpeg
                    + b"\r\n"
                )
            elif camera_error:
                yield _mjpeg_part(_error_frame(camera_error))
                break
    finally:
        release_camera(active_camera, preserve_error=camera_state == "error")
        flush = getattr(on_detection, "flush", None)
        if callable(flush):
            flush()


def get_live_counts() -> dict[str, int]:
    with camera_lock:
        return live_counts.copy()


def get_live_status() -> dict[str, str | bool | float | None]:
    global camera_persistence_ms, camera_persistence_queue_depth
    with camera_lock:
        persistence_metrics = getattr(camera_on_detection, "metrics", None)
        if isinstance(persistence_metrics, dict):
            camera_persistence_ms = float(
                persistence_metrics.get("write_ms", 0.0)
            )
            camera_persistence_queue_depth = int(
                persistence_metrics.get("queue_depth", 0)
            )
        return {
            "running": camera_state == "running",
            "status": camera_state,
            "fps": camera_fps,
            "capture_fps": camera_capture_fps,
            "inference_ms": camera_inference_ms,
            "render_encode_ms": camera_render_encode_ms,
            "frame_age_ms": camera_frame_age_ms,
            "persistence_ms": camera_persistence_ms,
            "persistence_enqueue_ms": camera_persistence_enqueue_ms,
            "persistence_queue_depth": camera_persistence_queue_depth,
            "persistence_queue_full_errors": int(
                persistence_metrics.get("queue_full_errors", 0)
                if isinstance(persistence_metrics, dict)
                else 0
            ),
            "dropped_frames": camera_dropped_frames,
            "display_fps": camera_display_fps,
            "frame_queue_depth": int(
                latest_frame_sequence > latest_processed_frame_sequence
            ),
            "error": camera_error,
            "model_loaded": model is not None,
        }


def release_camera(
    expected_camera: cv2.VideoCapture | None = None,
    *,
    preserve_error: bool = False,
) -> bool:
    """Release the webcam safely; repeated Stop requests are harmless."""
    with camera_release_lock:
        return _release_camera(expected_camera, preserve_error=preserve_error)


def _release_camera(
    expected_camera: cv2.VideoCapture | None,
    *,
    preserve_error: bool,
) -> bool:
    global camera, camera_error, camera_fps, camera_state, live_counts
    global capture_thread, inference_thread, camera_on_detection, latest_frame
    global latest_jpeg
    global latest_jpeg_sequence, latest_frame_sequence
    global latest_processed_frame_sequence, latest_frame_monotonic
    global camera_capture_fps, camera_inference_ms, camera_render_encode_ms
    global camera_frame_age_ms, camera_persistence_ms
    global camera_persistence_enqueue_ms, camera_persistence_queue_depth
    global camera_dropped_frames, camera_display_fps, latest_display_detections
    with camera_lock:
        if expected_camera is not None and camera is not expected_camera:
            return False
        active = camera
        was_running = active is not None
        callback = camera_on_detection
        flush = getattr(callback, "flush", None)
        camera_stop_event.set()
        if not preserve_error and camera_state != "error":
            camera_state = "stopping"
        release_error = None
        current_thread = threading.current_thread()
        active_capture_thread = capture_thread
        capture_worker_owns_camera = (
            active_capture_thread is not None
            and active_capture_thread is not current_thread
            and active_capture_thread.is_alive()
        )
        if active is not None and not capture_worker_owns_camera:
            try:
                active.release()
            except Exception as error:
                release_error = error
            finally:
                if camera is active and release_error is None:
                    camera = None
    with frame_condition:
        frame_condition.notify_all()
    workers = (capture_thread, inference_thread)
    shutdown_deadline = time.monotonic() + 15
    for worker in workers:
        if worker is not None and worker is not current_thread:
            worker.join(timeout=max(0, shutdown_deadline - time.monotonic()))
    active_workers = [
        worker for worker in workers
        if worker is not None and worker is not current_thread and worker.is_alive()
    ]
    worker_frames = sys._current_frames() if active_workers else {}
    for worker in active_workers:
        worker_frame = worker_frames.get(worker.ident)
        if worker_frame is None:
            logger.error(
                "Camera worker %s exceeded its shutdown deadline; "
                "its current Python stack is unavailable.",
                worker.name,
            )
        else:
            logger.error(
                "Camera worker %s exceeded its shutdown deadline; "
                "current Python stack:\n%s",
                worker.name,
                "".join(traceback.format_stack(worker_frame)),
            )
    flush_error = None
    inference_is_alive = inference_thread in active_workers
    if callable(flush) and not inference_is_alive:
        try:
            flush()
        except Exception as error:
            flush_error = error
    persistence_worker = getattr(callback, "worker", None)
    persistence_is_alive = (
        isinstance(persistence_worker, threading.Thread)
        and persistence_worker.is_alive()
    )
    failures = []
    if release_error is not None:
        failures.append(f"camera release failed: {release_error}")
    if active_workers:
        failures.extend(
            f"camera worker {worker.name} did not stop within 15 seconds"
            for worker in active_workers
        )
    if flush_error is not None:
        failures.append(f"final detection persistence failed: {flush_error}")
    with camera_lock:
        capture_thread = (
            capture_thread if capture_thread in active_workers else None
        )
        inference_thread = (
            inference_thread if inference_thread in active_workers else None
        )
        camera_on_detection = (
            callback
            if inference_is_alive or persistence_is_alive
            else None
        )
        latest_jpeg = None
        latest_jpeg_sequence = 0
        latest_display_detections = []
        latest_frame = None
        latest_frame_sequence = 0
        latest_processed_frame_sequence = 0
        latest_frame_monotonic = 0.0
        live_counts = {}
        camera_fps = 0.0
        camera_capture_fps = 0.0
        camera_inference_ms = 0.0
        camera_render_encode_ms = 0.0
        camera_frame_age_ms = 0.0
        camera_persistence_ms = 0.0
        camera_persistence_enqueue_ms = 0.0
        camera_persistence_queue_depth = 0
        camera_dropped_frames = 0
        camera_display_fps = 0.0
        if failures:
            camera_state = "error"
            camera_error = "; ".join(failures)
        elif not preserve_error:
            camera_state = "idle"
            camera_error = None
    if active_workers or release_error is not None:
        raise CameraShutdownIncompleteError("; ".join(failures)) from (
            release_error or flush_error
        )
    if failures:
        cause = release_error or flush_error
        raise RuntimeError("; ".join(failures)) from cause
    return was_running
