from io import BytesIO
import sqlite3

from PIL import Image
import pytest

from models.camera_reports import create_camera_session
from models.database import init_db
from services.image_storage_service import (
    ImageStorageError,
    ImageStorageService,
)


def _png_bytes(color=(20, 40, 60)):
    output = BytesIO()
    Image.new("RGB", (24, 16), color).save(output, format="PNG")
    return output.getvalue()


def _service(tmp_path, max_bytes=1024 * 1024):
    database_path = tmp_path / "images.db"
    init_db(str(database_path))
    return ImageStorageService(database_path, max_bytes), database_path


def test_images_persist_as_exact_blobs_with_owner_scoped_metadata_and_pagination(
    tmp_path,
):
    service, _ = _service(tmp_path)
    image_bytes = _png_bytes()
    service.create_detection_run("run-1", "owner", "run-1_photo.png")

    image = service.save_image(
        "owner",
        image_bytes,
        "photo.png",
        "image/png",
        "upload",
        detection_id="run-1",
        image_variant="original",
    )
    processed = service.save_image(
        "owner",
        image_bytes,
        "photo-annotated.png",
        "image/png",
        "upload",
        detection_id="run-1",
        image_variant="processed",
    )

    assert image["size_bytes"] == len(image_bytes)
    assert image["sha256"]
    assert service.get_image_bytes(image["image_id"], "owner") == image_bytes
    assert service.verify_image_integrity(image["image_id"], "owner")
    assert service.get_image(image["image_id"], "other-user") is None
    assert service.get_image_bytes(image["image_id"], "other-user") is None

    first_page = service.get_user_images("owner", limit=1, offset=0)
    second_page = service.get_user_images("owner", limit=1, offset=1)
    assert len(first_page) == len(second_page) == 1
    assert {
        first_page[0]["image_id"],
        second_page[0]["image_id"],
    } == {image["image_id"], processed["image_id"]}
    assert "image_blob" not in first_page[0]
    assert service.get_user_images("other-user") == []


def test_invalid_or_oversized_images_are_rejected_without_database_rows(tmp_path):
    service, database_path = _service(tmp_path, max_bytes=4096)

    with pytest.raises(ImageStorageError, match="valid supported image"):
        service.save_image(
            "owner",
            b"not an image",
            "invalid.png",
            "image/png",
            "upload",
        )
    with pytest.raises(ImageStorageError, match="MIME type"):
        service.save_image(
            "owner",
            _png_bytes(),
            "photo.jpg",
            "image/jpeg",
            "upload",
        )
    oversized_service = ImageStorageService(database_path, max_image_bytes=64)
    with pytest.raises(ImageStorageError, match="exceeds"):
        oversized_service.save_image(
            "owner", _png_bytes(), "photo.png", "image/png", "upload"
        )

    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM stored_images").fetchone()[0] == 0


def test_related_detection_and_report_ownership_are_enforced_and_rollback(tmp_path):
    service, database_path = _service(tmp_path)
    service.create_detection_run("owner-run", "owner", "owner.png")
    camera_session = create_camera_session("owner", str(database_path))
    image_bytes = _png_bytes()

    with pytest.raises(ImageStorageError, match="detection does not belong"):
        service.save_image(
            "other-user",
            image_bytes,
            "photo.png",
            "image/png",
            "upload",
            detection_id="owner-run",
        )
    with pytest.raises(ImageStorageError, match="report does not belong"):
        service.save_image(
            "other-user",
            image_bytes,
            "proof.png",
            "image/png",
            "report_proof",
            report_id=camera_session["session_id"],
            image_variant="report",
        )

    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM stored_images").fetchone()[0] == 0


def test_source_key_makes_import_repeatable_without_overwriting_existing_blob(
    tmp_path,
):
    service, _ = _service(tmp_path)
    image_bytes = _png_bytes()
    service.create_detection_run("legacy-run", "owner", "legacy.png")
    first = service.save_image(
        "owner",
        image_bytes,
        "legacy.png",
        "image/png",
        "upload",
        detection_id="legacy-run",
        image_variant="original",
        source_key="legacy-file-key",
    )
    repeated = service.save_image(
        "owner",
        image_bytes,
        "legacy.png",
        "image/png",
        "upload",
        detection_id="legacy-run",
        image_variant="original",
        source_key="legacy-file-key",
    )
    duplicate_path = service.save_image(
        "owner",
        image_bytes,
        "legacy-copy.png",
        "image/png",
        "upload",
        detection_id="legacy-run",
        image_variant="original",
        source_key="legacy-copy-key",
    )

    assert first["created"] is True
    assert repeated["created"] is False
    assert duplicate_path["created"] is False
    assert repeated["image_id"] == first["image_id"]
    assert duplicate_path["image_id"] == first["image_id"]
    with pytest.raises(ImageStorageError, match="different image data"):
        service.save_image(
            "owner",
            _png_bytes(color=(90, 80, 70)),
            "legacy.png",
            "image/png",
            "upload",
            detection_id="legacy-run",
            image_variant="original",
            source_key="legacy-file-key",
        )
    assert service.get_image_bytes(first["image_id"], "owner") == image_bytes


def test_delete_and_integrity_checks_are_owner_scoped(tmp_path):
    service, database_path = _service(tmp_path)
    image = service.save_image(
        "owner",
        _png_bytes(),
        "photo.png",
        "image/png",
        "report_proof",
        image_variant="report",
    )

    assert not service.delete_image(image["image_id"], "other-user")
    assert service.verify_image_integrity(image["image_id"], "owner")
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE stored_images SET image_blob = ? WHERE image_id = ?",
            (
                sqlite3.Binary(b"x" * image["size_bytes"]),
                image["image_id"],
            ),
        )
    assert not service.verify_image_integrity(image["image_id"], "owner")
    assert service.delete_image(image["image_id"], "owner")
    assert service.get_image(image["image_id"], "owner") is None


def test_blob_service_refuses_supabase_mode_without_fallback(tmp_path):
    with pytest.raises(ImageStorageError, match="only in local storage mode"):
        ImageStorageService(tmp_path / "cloud.db", storage_mode="supabase")
