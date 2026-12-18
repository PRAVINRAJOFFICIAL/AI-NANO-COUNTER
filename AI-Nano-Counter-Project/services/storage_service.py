from __future__ import annotations

from pathlib import Path
from typing import Iterable

from config.storage import StorageConfig, load_storage_config

try:
    from supabase import create_client
except ImportError:
    create_client = None


class StorageUploadError(RuntimeError):
    pass


class StorageService:
    ALLOWED_IMAGE_TYPES = {
        "image/jpeg": ".jpg",
        "image/png": ".png",
    }

    def __init__(self, config: StorageConfig | None = None):
        self.config = config or load_storage_config()
        self._client = None
        if self.config.enabled:
            if create_client is None:
                raise RuntimeError("supabase-py is required for Supabase Storage.")
            # The service-role key is server-only. Never pass it to templates or browser JS.
            key = self.config.service_role_key or self.config.anon_key
            self._client = create_client(self.config.url, key)

    def validate_image(self, filename: str, content_type: str, size: int) -> str:
        if size > self.config.max_upload_bytes:
            raise StorageUploadError(
                f"Image exceeds the {self.config.max_upload_bytes // 1024 // 1024} MB upload limit."
            )
        if content_type not in self.ALLOWED_IMAGE_TYPES:
            raise StorageUploadError("Only JPG, JPEG and PNG images are supported.")
        suffix = Path(filename).suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png"}:
            raise StorageUploadError("The selected image has an invalid filename.")
        return suffix

    def signed_url(self, bucket: str, path: str) -> str:
        if not self._client:
            raise StorageUploadError("Supabase Storage is not configured.")
        response = self._client.storage.from_(bucket).create_signed_url(path, self.config.signed_url_seconds)
        if isinstance(response, dict):
            url = response.get("signedURL") or response.get("signedUrl")
        else:
            url = getattr(response, "signed_url", None)
        if not url:
            raise StorageUploadError("A secure download URL could not be created.")
        if str(url).startswith("/"):
            return f"{self.config.url}/storage/v1{url}"
        return str(url)

    def download(self, bucket: str, path: str) -> bytes:
        if not self._client:
            raise StorageUploadError("Supabase Storage is not configured.")
        try:
            data = self._client.storage.from_(bucket).download(path)
        except Exception as error:
            raise StorageUploadError("The stored file could not be downloaded.") from error
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise StorageUploadError("Supabase Storage returned an invalid file.")
        return bytes(data)

    def delete(self, bucket: str, paths: Iterable[str]) -> None:
        path_list = [path for path in paths if path]
        if not path_list or not self._client:
            return
        try:
            self._client.storage.from_(bucket).remove(path_list)
        except Exception as error:
            raise StorageUploadError("One or more stored files could not be deleted.") from error
