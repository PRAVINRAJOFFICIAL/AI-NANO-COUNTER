from types import SimpleNamespace

import pytest

from config.storage import StorageConfig, load_storage_config
from services.storage_service import StorageService, StorageUploadError


def test_storage_validation_rejects_oversized_and_unsupported_files():
    config = StorageConfig(
        url="https://example.supabase.co",
        anon_key="anon",
        service_role_key="",
        bucket="images",
        camera_bucket="camera",
        report_bucket="reports",
        max_upload_bytes=100,
        signed_url_seconds=900,
    )
    service = StorageService(config)

    with pytest.raises(StorageUploadError, match="exceeds"):
        service.validate_image("photo.jpg", "image/jpeg", 101)
    with pytest.raises(StorageUploadError, match="JPG"):
        service.validate_image("photo.gif", "image/gif", 10)


def test_storage_validation_accepts_jpeg_and_png():
    config = StorageConfig(
        url="", anon_key="", service_role_key="", bucket="images",
        camera_bucket="camera", report_bucket="reports",
        max_upload_bytes=100, signed_url_seconds=900,
    )
    service = StorageService(config)

    assert service.validate_image("photo.jpg", "image/jpeg", 50) == ".jpg"
    assert service.validate_image("photo.PNG", "image/png", 50) == ".png"


def test_signed_url_is_never_returned_without_storage_configuration():
    config = StorageConfig(
        url="", anon_key="", service_role_key="", bucket="images",
        camera_bucket="camera", report_bucket="reports",
        max_upload_bytes=100, signed_url_seconds=900,
    )
    service = StorageService(config)

    with pytest.raises(StorageUploadError, match="not configured"):
        service.signed_url("images", "user/file.jpg")


def test_private_storage_download_returns_bytes_and_surfaces_provider_errors():
    config = StorageConfig(
        url="https://example.supabase.co",
        anon_key="",
        service_role_key="server-key",
        bucket="images",
        camera_bucket="camera",
        report_bucket="reports",
        max_upload_bytes=100,
        signed_url_seconds=900,
        mode="supabase",
    )
    service = StorageService(config)

    class Bucket:
        def download(self, path):
            assert path == "owner/session/proof.jpg"
            return bytearray(b"proof-image")

    class Storage:
        def from_(self, bucket):
            assert bucket == "camera"
            return Bucket()

    service._client = type("Client", (), {"storage": Storage()})()
    assert service.download("camera", "owner/session/proof.jpg") == b"proof-image"

    class FailingBucket:
        def download(self, _path):
            raise OSError("storage unavailable")

    service._client.storage = type(
        "FailingStorage",
        (),
        {"from_": lambda _self, _bucket: FailingBucket()},
    )()
    with pytest.raises(StorageUploadError, match="could not be downloaded"):
        service.download("camera", "owner/session/proof.jpg")


def test_supabase_storage_requires_server_role_key_not_just_anon_key(monkeypatch):
    monkeypatch.setenv("STORAGE_MODE", "supabase")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "public-anon-key")
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)

    with pytest.raises(RuntimeError, match="SUPABASE_SERVICE_ROLE_KEY"):
        load_storage_config()
