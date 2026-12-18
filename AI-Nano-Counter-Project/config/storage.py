from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class StorageConfig:
    url: str
    anon_key: str
    service_role_key: str
    bucket: str
    camera_bucket: str
    report_bucket: str
    max_upload_bytes: int
    signed_url_seconds: int
    mode: str = "local"

    @property
    def enabled(self) -> bool:
        if self.mode.lower() != "supabase":
            return False
        placeholder_markers = ("your-project", "replace-", "your-supabase")
        url_valid = bool(self.url) and not any(
            mark in self.url.lower() for mark in placeholder_markers
        )
        key_valid = bool(self.service_role_key) and not any(
            mark in self.service_role_key.lower()
            for mark in placeholder_markers
        )
        return url_valid and key_valid


def load_storage_config() -> StorageConfig:
    max_upload_bytes = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
    signed_url_seconds = int(os.getenv("SIGNED_URL_SECONDS", "900"))
    if max_upload_bytes < 1:
        raise ValueError("MAX_UPLOAD_BYTES must be greater than zero.")
    if signed_url_seconds < 1:
        raise ValueError("SIGNED_URL_SECONDS must be greater than zero.")
    config = StorageConfig(
        url=os.getenv("SUPABASE_URL", "").rstrip("/"),
        anon_key=os.getenv("SUPABASE_ANON_KEY", "") or os.getenv("SUPABASE_KEY", ""),
        service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""),
        bucket=os.getenv("SUPABASE_UPLOAD_BUCKET", "nano-counter-images"),
        camera_bucket=os.getenv("SUPABASE_CAMERA_BUCKET", "nano-counter-camera"),
        report_bucket=os.getenv("SUPABASE_REPORT_BUCKET", "nano-counter-reports"),
        max_upload_bytes=max_upload_bytes,
        signed_url_seconds=signed_url_seconds,
        mode=os.getenv("STORAGE_MODE", "local"),
    )
    if config.mode.lower() == "supabase" and not config.enabled:
        raise RuntimeError(
            "Supabase storage mode requires a valid SUPABASE_URL and "
            "server-only SUPABASE_SERVICE_ROLE_KEY."
        )
    return config
