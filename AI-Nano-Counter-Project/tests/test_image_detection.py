from collections import Counter
from io import BytesIO
import re
import sqlite3

import cv2
import numpy as np
import pytest
from PIL import Image

import ai.detector as detector
import app as flask_app
from models.database import init_db
from tools.evaluate_detection import _class_id_mapping, _threshold_metrics


class FakeBox:
    def __init__(self, class_id, confidence, coordinates):
        self.cls = np.array([class_id], dtype=np.float32)
        self.conf = np.array([confidence], dtype=np.float32)
        self.xyxy = np.array([coordinates], dtype=np.float32)


class FakeResult:
    names = {0: "traffic_light", 1: "person"}

    def __init__(self, boxes):
        self.boxes = boxes

    def plot(self, **kwargs):
        self.plot_options = kwargs
        return np.zeros((24, 32, 3), dtype=np.uint8)


def png_bytes():
    encoded, buffer = cv2.imencode(
        ".png",
        np.full((24, 32, 3), 127, dtype=np.uint8),
    )
    assert encoded
    return buffer.tobytes()


def ten_tomato_image():
    image = np.full((225, 225, 3), 255, dtype=np.uint8)
    centers = [
        (110, 45),
        (60, 90), (110, 90), (165, 90),
        (60, 138), (110, 138), (165, 138),
        (60, 187), (110, 187), (165, 187),
    ]
    for center_x, center_y in centers:
        cv2.ellipse(
            image,
            (center_x, center_y),
            (19, 17),
            0,
            0,
            360,
            (25, 25, 225),
            -1,
        )
        calyx = np.array([
            [center_x, center_y - 15],
            [center_x - 8, center_y - 25],
            [center_x - 4, center_y - 16],
            [center_x, center_y - 22],
            [center_x + 4, center_y - 16],
            [center_x + 8, center_y - 25],
            [center_x + 5, center_y - 14],
        ], dtype=np.int32)
        cv2.fillPoly(image, [calyx], (35, 135, 35))
    return image


def test_model_is_loaded_once_from_required_project_weights(tmp_path, monkeypatch):
    model_path = tmp_path / "yolo11l.pt"
    model_path.write_bytes(b"test weights")
    loaded_paths = []
    fake_model = object()

    def load_model(path):
        loaded_paths.append(path)
        return fake_model

    monkeypatch.setattr(detector, "MODEL_PATH", model_path)
    monkeypatch.setattr(detector, "model", None)
    monkeypatch.setattr(detector, "YOLO", load_model)

    assert detector._get_model() is fake_model
    assert detector._get_model() is fake_model
    assert loaded_paths == [str(model_path)]


def test_detect_image_uses_large_input_and_class_aware_nms(tmp_path, monkeypatch):
    source = tmp_path / "source.png"
    source.write_bytes(png_bytes())
    output = tmp_path / "results" / "annotated.jpg"
    result = FakeResult([FakeBox(0, 0.91, [1, 2, 20, 22])])

    class FakeModel:
        options = None

        def predict(self, **kwargs):
            self.options = kwargs
            return [result]

    model = FakeModel()
    monkeypatch.setattr(detector, "_get_model", lambda: model)

    results = detector.detect_image(
        source,
        output_path=output,
        confidence=0.35,
        image_size=1536,
        nms_iou=0.5,
    )

    assert results == [result]
    assert output.is_file()
    assert model.options["conf"] == 0.35
    assert model.options["imgsz"] == 1536
    assert model.options["iou"] == 0.5
    assert model.options["agnostic_nms"] is False
    assert model.options["source"].shape == (24, 32, 3)
    assert result.plot_options == {"conf": True, "labels": True, "boxes": True}


def test_detect_image_processes_bytes_and_returns_annotated_jpeg_without_file_io(
    monkeypatch,
):
    result = FakeResult([FakeBox(1, 0.88, [2, 3, 18, 20])])

    class FakeModel:
        def predict(self, **kwargs):
            assert isinstance(kwargs["source"], np.ndarray)
            assert kwargs["save"] is False
            return [result]

    monkeypatch.setattr(detector, "_get_model", lambda: FakeModel())
    results = detector.detect_image(
        png_bytes(),
        confidence=0.35,
        image_size=960,
        nms_iou=0.45,
        save_output=False,
    )

    decoded = cv2.imdecode(
        np.frombuffer(results[0].annotated_image_bytes, dtype=np.uint8),
        cv2.IMREAD_COLOR,
    )
    assert decoded is not None
    assert decoded.shape == (24, 32, 3)


def test_detect_image_decodes_exif_orientation_into_model_input(tmp_path, monkeypatch):
    source = tmp_path / "rotated.jpg"
    image = Image.new("RGB", (32, 24), "red")
    exif = Image.Exif()
    exif[274] = 6
    image.save(source, exif=exif)
    result = FakeResult([])

    class FakeModel:
        def predict(self, **kwargs):
            assert kwargs["source"].shape == (32, 24, 3)
            return [result]

    monkeypatch.setattr(detector, "_get_model", lambda: FakeModel())

    detector.detect_image(source, output_path=tmp_path / "annotated.jpg")


def test_tomato_fallback_counts_separate_regions_and_saves_annotations(
    tmp_path,
    monkeypatch,
):
    source = tmp_path / "tomatoes.png"
    image = ten_tomato_image()
    assert cv2.imwrite(str(source), image)
    output = tmp_path / "annotated.jpg"

    class TomatoResult:
        names = {0: "frisbee"}
        boxes = [FakeBox(0, 0.633, [20, 20, 50, 50])]

        def plot(self, **_kwargs):
            annotated = image.copy()
            cv2.rectangle(annotated, (20, 20), (50, 50), (255, 0, 255), 3)
            return annotated

    result = TomatoResult()

    class EmptyModel:
        def predict(self, **_kwargs):
            return [result]

    monkeypatch.setattr(detector, "_get_model", lambda: EmptyModel())

    results = detector.detect_image(source, output_path=output)

    detections = detector.get_valid_detections(results[0], confidence=0.55)
    assert len(detections) == 10
    assert all(detection["class_name"] == "Tomato" for detection in detections)
    assert "frisbee" not in {detection["class_name"] for detection in detections}
    assert all(detection["confidence"] is None for detection in detections)
    assert results[0].detection_source == "opencv_tomato_fallback"
    assert output.is_file()
    annotated = cv2.imread(str(output))
    assert annotated is not None
    assert annotated.shape[:2] == image.shape[:2]
    assert not np.any(
        (annotated[:, :, 0] > 200)
        & (annotated[:, :, 1] < 60)
        & (annotated[:, :, 2] > 200)
    )


def test_tomato_fallback_reports_when_image_is_not_suitable(
    tmp_path,
    monkeypatch,
):
    source = tmp_path / "plain.png"
    assert cv2.imwrite(
        str(source),
        np.full((48, 64, 3), 127, dtype=np.uint8),
    )
    result = FakeResult([])

    class EmptyModel:
        def predict(self, **_kwargs):
            return [result]

    monkeypatch.setattr(detector, "_get_model", lambda: EmptyModel())

    results = detector.detect_image(source, output_path=tmp_path / "plain.jpg")

    assert detector.get_valid_detections(results[0], confidence=0.55) == []
    assert "No count was estimated" in results[0].detection_message


def test_detect_image_wraps_inference_errors_with_actionable_context(
    tmp_path,
    monkeypatch,
):
    source = tmp_path / "source.png"
    source.write_bytes(png_bytes())

    class FailingModel:
        def predict(self, **_kwargs):
            raise OSError("device inference failed")

    monkeypatch.setattr(detector, "_get_model", lambda: FailingModel())

    with pytest.raises(
        detector.ImageDetectionError,
        match="YOLO11L could not analyze this image: device inference failed",
    ):
        detector.detect_image(source)


def test_detect_image_rejects_corrupt_image(tmp_path):
    source = tmp_path / "corrupt.jpg"
    source.write_bytes(b"not an image")

    with pytest.raises(detector.InvalidImageError, match="corrupted"):
        detector.detect_image(source)


def test_valid_detections_filter_invalid_boxes_and_keep_confidence():
    result = FakeResult([
        FakeBox(0, 0.91, [1, 2, 20, 22]),
        FakeBox(1, 0.20, [2, 2, 12, 15]),
        FakeBox(1, float("nan"), [2, 2, 12, 15]),
        FakeBox(1, 0.85, [9, 9, 3, 15]),
        FakeBox(99, 0.85, [1, 2, 10, 20]),
    ])

    detections = detector.get_valid_detections(result, confidence=0.35)

    assert detections == [{
        "class_name": "traffic light",
        "class_id": 0,
        "confidence": pytest.approx(0.91),
        "bbox": [1.0, 2.0, 20.0, 22.0],
    }]
    counts = Counter(detection["class_name"] for detection in detections)
    assert sum(counts.values()) == len(detections) == 1


def test_valid_detections_remove_near_duplicate_same_class_boxes():
    result = FakeResult([
        FakeBox(1, 0.91, [10, 10, 40, 40]),
        FakeBox(1, 0.82, [11, 11, 39, 39]),
        FakeBox(1, 0.70, [100, 100, 130, 130]),
    ])

    detections = detector.get_valid_detections(result, confidence=0.35)

    assert len(detections) == 2
    assert detections[0]["bbox"] == [10.0, 10.0, 40.0, 40.0]


def test_low_confidence_apple_egg_candidate_is_not_retainted():
    result = FakeResult([
        FakeBox(0, 0.371, [10, 10, 40, 40]),
    ])

    detections = detector.get_valid_detections(result, confidence=0.45)

    assert detections == []


def test_chair_image_tomato_fallback_does_not_override_structural_yolo(
    tmp_path,
    monkeypatch,
):
    source = tmp_path / "chairs.png"
    assert cv2.imwrite(
        str(source),
        np.full((148, 261, 3), 220, dtype=np.uint8),
    )
    output = tmp_path / "chairs-result.jpg"
    result = FakeResult([
        FakeBox(1, 0.925, [10, 10, 40, 90]),
        FakeBox(1, 0.912, [50, 10, 80, 90]),
    ])

    class ChairModel:
        def predict(self, **_kwargs):
            return [result]

    monkeypatch.setattr(detector, "_get_model", lambda: ChairModel())
    monkeypatch.setattr(
        detector,
        "_detect_tomato_color_regions",
        lambda _image: ([{
            "class_name": "Tomato",
            "confidence": None,
            "bbox": [1, 1, 20, 20],
        }], True),
    )

    detected = detector.detect_image(
        source,
        output_path=output,
        confidence=0.35,
    )
    detections = detector.get_valid_detections(detected[0], 0.35)

    assert [item["class_name"] for item in detections] == ["person", "person"]


@pytest.fixture
def image_client(tmp_path, monkeypatch):
    database_path = tmp_path / "application.db"
    upload_folder = tmp_path / "uploads"
    output_folder = tmp_path / "output"
    upload_folder.mkdir()
    output_folder.mkdir()
    analytics_db = tmp_path / "analytics.db"
    with sqlite3.connect(analytics_db) as connection:
        connection.execute(
            """
            CREATE TABLE detections (
                id INTEGER PRIMARY KEY,
                user_id TEXT,
                image_name TEXT,
                object_name TEXT,
                object_count INTEGER,
                total_objects INTEGER,
                detected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )

    init_db(str(database_path))
    monkeypatch.setitem(flask_app.app.config, "DATABASE", str(database_path))
    monkeypatch.setitem(flask_app.app.config, "UPLOAD_FOLDER", str(upload_folder))
    monkeypatch.setitem(flask_app.app.config, "OUTPUT_FOLDER", str(output_folder))
    monkeypatch.setitem(
        flask_app.app.config,
        "ANALYTICS_DATABASE",
        str(analytics_db),
    )
    monkeypatch.setitem(
        flask_app.app.config,
        "IMAGE_CONFIDENCE_THRESHOLD",
        0.35,
    )
    monkeypatch.setitem(flask_app.app.config, "IMAGE_INFERENCE_SIZE", 1280)
    monkeypatch.setitem(flask_app.app.config, "IMAGE_NMS_IOU", 0.45)
    with flask_app.app.test_client() as client:
        with client.session_transaction() as browser_session:
            browser_session["user"] = {
                "uid": "image-test-user",
                "user_id": "image-test-user",
                "firebase_authenticated": True,
            }
        yield client, upload_folder, output_folder, analytics_db


def test_detect_route_renders_counts_images_and_confidence(
    image_client,
    monkeypatch,
):
    client, upload_folder, output_folder, analytics_db = image_client
    monkeypatch.setitem(flask_app.app.config, "IMAGE_INFERENCE_SIZE", 1536)
    monkeypatch.setitem(flask_app.app.config, "IMAGE_NMS_IOU", 0.5)
    boxes = [
        FakeBox(0, 0.91, [1, 2, 20, 22]),
        FakeBox(1, 0.78, [3, 4, 18, 21]),
        FakeBox(0, 0.72, [8, 2, 28, 22]),
    ]
    result = FakeResult(boxes)
    call_arguments = {}

    def fake_detect_image(
        source,
        *,
        output_path,
        confidence,
        image_size,
        nms_iou,
        save_output,
    ):
        call_arguments.update(
            source=source,
            confidence=confidence,
            image_size=image_size,
            nms_iou=nms_iou,
        )
        assert isinstance(source, bytes)
        assert output_path is None
        assert save_output is False
        encoded, output = cv2.imencode(".jpg", result.plot())
        assert encoded
        result.annotated_image_bytes = output.tobytes()
        return [result]

    monkeypatch.setattr(flask_app, "detect_image", fake_detect_image)

    response = client.post(
        "/detect",
        data={"image": (BytesIO(png_bytes()), "../sample.png")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert b"Total objects" in response.data
    assert b"traffic light" in response.data
    assert b"person" in response.data
    assert b"91.0%" in response.data
    assert b"78.0%" in response.data
    assert b"Original uploaded image" in response.data
    assert call_arguments["confidence"] == 0.35
    assert call_arguments["image_size"] == 1536
    assert call_arguments["nms_iou"] == 0.5
    assert call_arguments["source"] == png_bytes()
    assert not list(upload_folder.iterdir())
    assert not list(output_folder.iterdir())
    original_url = re.search(
        rb'<img src="([^"]+)" alt="Original uploaded image">',
        response.data,
    ).group(1).decode()
    processed_url = re.search(
        rb'<img src="([^"]+)" alt="Annotated image with detected objects, labels, and confidence scores">',
        response.data,
    ).group(1).decode()
    assert client.get(original_url).status_code == 200
    assert client.get(processed_url).status_code == 200
    image_id = original_url.split("/")[-2]
    with sqlite3.connect(flask_app.app.config["DATABASE"]) as connection:
        image_rows = connection.execute(
            """
            SELECT image_variant, image_blob, detection_id
            FROM stored_images WHERE user_id = 'image-test-user'
            ORDER BY image_variant
            """
        ).fetchall()
    assert {row[0] for row in image_rows} == {"original", "processed"}
    assert all(row[2] == image_id for row in image_rows)
    original_response = client.get(original_url)
    assert original_response.data == png_bytes()
    original_response.close()
    assert client.get(f"/static/uploads/images/{image_id}.png").status_code == 404
    with client.session_transaction() as browser_session:
        browser_session["user"] = {
            "uid": "another-user",
            "user_id": "another-user",
            "firebase_authenticated": True,
        }
    assert client.get(original_url).status_code == 404

    with sqlite3.connect(analytics_db) as connection:
        records = connection.execute(
            "SELECT object_name, object_count, total_objects FROM detections"
        ).fetchall()
    assert set(records) == {
        ("traffic light", 2, 3),
        ("person", 1, 3),
    }


def test_empty_detections_are_shown_as_empty_not_fabricated(image_client, monkeypatch):
    client, _, output_folder, _ = image_client
    result = FakeResult([])

    def fake_detect_image(
        source,
        *,
        output_path,
        confidence,
        image_size,
        nms_iou,
        save_output,
    ):
        assert isinstance(source, bytes)
        assert output_path is None
        assert save_output is False
        assert confidence == 0.35
        assert image_size == 1280
        assert nms_iou == 0.45
        encoded, output = cv2.imencode(".jpg", result.plot())
        assert encoded
        result.annotated_image_bytes = output.tobytes()
        return [result]

    monkeypatch.setattr(flask_app, "detect_image", fake_detect_image)
    response = client.post(
        "/detect",
        data={"image": (BytesIO(png_bytes()), "empty.png")},
        content_type="multipart/form-data",
    )

    assert response.status_code == 200
    assert b"No supported objects detected" in response.data
    assert b"Total objects</span></div>" in response.data
    assert b"<strong>0</strong>" in response.data
    assert not list(output_folder.iterdir())


def test_corrupt_upload_shows_clear_error(image_client, monkeypatch):
    client, _, _, _ = image_client

    def reject_corrupt_image(
        source,
        *,
        output_path,
        confidence,
        image_size,
        nms_iou,
        save_output,
    ):
        assert source == b"broken"
        assert output_path is None
        assert save_output is False
        assert confidence == 0.35
        assert image_size == 1280
        assert nms_iou == 0.45
        raise detector.InvalidImageError("The uploaded file is corrupted.")

    monkeypatch.setattr(flask_app, "detect_image", reject_corrupt_image)
    response = client.post(
        "/detect",
        data={"image": (BytesIO(b"broken"), "broken.png")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"The uploaded file is corrupted." in response.data


def test_oversized_request_shows_a_clear_upload_error(image_client, monkeypatch):
    client, *_ = image_client
    monkeypatch.setitem(flask_app.app.config, "MAX_UPLOAD_BYTES", 1024 * 1024)
    monkeypatch.setitem(flask_app.app.config, "MAX_CONTENT_LENGTH", 128)

    response = client.post(
        "/detect",
        data={"image": (BytesIO(b"x" * 1024), "large.jpg")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"The request exceeds the 1 MB upload limit." in response.data


def test_dashboard_analytics_sums_class_counts_once_per_image(image_client):
    _, _, _, analytics_db = image_client
    with sqlite3.connect(analytics_db) as connection:
        connection.executemany(
            """
            INSERT INTO detections(
                user_id, image_name, object_name, object_count, total_objects
            ) VALUES(?,?,?,?,?)
            """,
            [
                ("image-test-user", "first-image.png", "person", 2, 3),
                ("image-test-user", "first-image.png", "chair", 1, 3),
                ("image-test-user", "second-image.png", "person", 1, 1),
            ],
        )

    summary = flask_app.get_user_detection_summary("image-test-user")

    assert summary["total_images"] == 2
    assert summary["total_objects"] == 4
    assert summary["chart_labels"] == ["person", "chair"]
    assert summary["chart_values"] == [3, 1]
    assert sum(summary["daily_values"]) == 4


def test_threshold_evaluator_does_not_match_duplicate_boxes_twice():
    samples = [(
        [
            (0, 0.91, (0.0, 0.0, 10.0, 10.0)),
            (0, 0.80, (0.0, 0.0, 10.0, 10.0)),
        ],
        [
            (0, (0.0, 0.0, 10.0, 10.0)),
            (0, (20.0, 20.0, 30.0, 30.0)),
        ],
    )]

    low_cutoff = _threshold_metrics(samples, 0.25)
    high_cutoff = _threshold_metrics(samples, 0.85)

    assert low_cutoff == (0.5, 0.5, pytest.approx(0.5))
    assert high_cutoff == (1.0, 0.5, pytest.approx(2 / 3))


def test_threshold_evaluator_requires_model_class_ids_to_match_dataset():
    with pytest.raises(ValueError, match="uses ID 0, but the model uses ID 9"):
        _class_id_mapping(["traffic light"], {9: "traffic light"})
