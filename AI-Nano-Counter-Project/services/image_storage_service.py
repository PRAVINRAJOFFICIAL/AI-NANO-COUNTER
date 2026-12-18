from __future__ import annotations

import hashlib
import os
import sqlite3
import warnings
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from models.database import DEFAULT_DB_PATH, get_db_connection


class ImageStorageError(RuntimeError):
    pass


class ImageStorageService:
    IMAGE_TYPES = {
        "image/jpeg": {".jpg", ".jpeg"},
        "image/png": {".png"},
    }
    IMAGE_CATEGORIES = {"upload", "camera_proof", "report_proof"}
    IMAGE_VARIANTS = {"original", "processed", "proof", "report"}

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        max_image_bytes: int = 10 * 1024 * 1024,
        storage_mode: str | None = None,
    ):
        selected_mode = storage_mode or os.getenv("STORAGE_MODE", "local")
        if selected_mode.strip().lower() != "local":
            raise ImageStorageError(
                "SQLite BLOB storage is available only in local storage mode."
            )
        if max_image_bytes < 1:
            raise ValueError("max_image_bytes must be greater than zero.")
        self.db_path = str(db_path)
        self.max_image_bytes = max_image_bytes

    def validate_image_bytes(
        self,
        filename: str,
        mime_type: str,
        image_bytes: bytes,
    ) -> tuple[str, str]:
        if not isinstance(image_bytes, bytes) or not image_bytes:
            raise ImageStorageError("The image must contain non-empty binary data.")
        if len(image_bytes) > self.max_image_bytes:
            raise ImageStorageError(
                f"Image exceeds the {self.max_image_bytes} byte storage limit."
            )
        suffix = Path(filename).suffix.lower()
        if mime_type not in self.IMAGE_TYPES:
            raise ImageStorageError("Only JPEG and PNG images are supported.")
        if suffix not in self.IMAGE_TYPES[mime_type]:
            raise ImageStorageError("The filename extension does not match the image type.")

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(BytesIO(image_bytes)) as image:
                    image_format = image.format
                    image.verify()
                with Image.open(BytesIO(image_bytes)) as image:
                    image.load()
        except (
            Image.DecompressionBombError,
            Image.DecompressionBombWarning,
            OSError,
            UnidentifiedImageError,
            ValueError,
        ) as error:
            raise ImageStorageError(
                "The uploaded bytes are not a valid supported image."
            ) from error

        expected_format = "JPEG" if mime_type == "image/jpeg" else "PNG"
        if image_format != expected_format:
            raise ImageStorageError("The image content does not match its MIME type.")
        return suffix, hashlib.sha256(image_bytes).hexdigest()

    def create_detection_run(
        self,
        detection_id: str,
        user_id: str | int,
        image_name: str,
        created_at: str | None = None,
    ) -> bool:
        owner = str(user_id).strip()
        if not owner:
            raise ValueError("user_id must not be empty.")
        if not detection_id or not image_name:
            raise ValueError("detection_id and image_name must not be empty.")
        timestamp = created_at or datetime.now(timezone.utc).isoformat(
            timespec="milliseconds"
        )
        conn = get_db_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT user_id, image_name
                FROM image_detection_runs
                WHERE detection_id = ?
                """,
                (detection_id,),
            ).fetchone()
            if row:
                if row["user_id"] != owner or row["image_name"] != image_name:
                    raise ImageStorageError(
                        "The detection ID is already associated with another record."
                    )
                conn.commit()
                return False
            conn.execute(
                """
                INSERT INTO image_detection_runs(
                    detection_id, user_id, image_name, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (detection_id, owner, image_name, timestamp),
            )
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def save_image(
        self,
        user_id: str | int,
        image_bytes: bytes,
        filename: str,
        mime_type: str,
        image_category: str,
        *,
        detection_id: str | None = None,
        report_id: str | None = None,
        image_variant: str = "original",
        source_key: str | None = None,
    ) -> dict[str, Any]:
        owner = str(user_id).strip()
        if not owner:
            raise ValueError("user_id must not be empty.")
        if image_category not in self.IMAGE_CATEGORIES:
            raise ValueError("Unsupported image category.")
        if image_variant not in self.IMAGE_VARIANTS:
            raise ValueError("Unsupported image variant.")
        safe_filename = Path(filename).name
        if not safe_filename:
            raise ValueError("filename must not be empty.")
        data = bytes(image_bytes)
        _, checksum = self.validate_image_bytes(
            safe_filename,
            mime_type,
            data,
        )
        if source_key is not None and not source_key.strip():
            raise ValueError("source_key must be non-empty when supplied.")

        image_id = uuid4().hex
        created_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        conn = get_db_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            if detection_id is not None:
                detection = conn.execute(
                    """
                    SELECT user_id FROM image_detection_runs
                    WHERE detection_id = ?
                    """,
                    (detection_id,),
                ).fetchone()
                if detection is None or detection["user_id"] != owner:
                    raise ImageStorageError(
                        "The detection does not belong to this user."
                    )
            if report_id is not None:
                report = conn.execute(
                    """
                    SELECT user_id FROM camera_sessions
                    WHERE session_id = ?
                    """,
                    (report_id,),
                ).fetchone()
                if report is None or report["user_id"] != owner:
                    raise ImageStorageError("The report does not belong to this user.")

            if source_key is not None:
                existing = conn.execute(
                    """
                    SELECT image_id, user_id, filename, mime_type, size_bytes,
                           image_category, detection_id, report_id, image_variant,
                           sha256, source_key, created_at, image_blob
                    FROM stored_images WHERE source_key = ?
                    """,
                    (source_key,),
                ).fetchone()
                if existing:
                    if (
                        existing["user_id"] != owner
                        or existing["image_category"] != image_category
                        or existing["detection_id"] != detection_id
                        or existing["report_id"] != report_id
                        or existing["image_variant"] != image_variant
                        or existing["sha256"] != checksum
                        or existing["size_bytes"] != len(data)
                    ):
                        raise ImageStorageError(
                            "A migration source key already exists with different image data."
                        )
                    if hashlib.sha256(bytes(existing["image_blob"])).hexdigest() != checksum:
                        raise ImageStorageError(
                            "The existing image BLOB failed its integrity check."
                        )
                    conn.commit()
                    result = dict(existing)
                    result.pop("image_blob", None)
                    result["created"] = False
                    return result

            if image_category == "upload" and detection_id is not None:
                existing = conn.execute(
                    """
                    SELECT image_id, user_id, filename, mime_type, size_bytes,
                           image_category, detection_id, report_id, image_variant,
                           sha256, source_key, created_at, image_blob
                    FROM stored_images
                    WHERE detection_id = ? AND image_variant = ?
                      AND image_category = 'upload'
                    """,
                    (detection_id, image_variant),
                ).fetchone()
                if existing:
                    if (
                        existing["user_id"] != owner
                        or existing["sha256"] != checksum
                        or existing["size_bytes"] != len(data)
                    ):
                        raise ImageStorageError(
                            "The detection already has a different image for this variant."
                        )
                    if hashlib.sha256(bytes(existing["image_blob"])).hexdigest() != checksum:
                        raise ImageStorageError(
                            "The existing image BLOB failed its integrity check."
                        )
                    conn.commit()
                    result = dict(existing)
                    result.pop("image_blob", None)
                    result["created"] = False
                    return result

            conn.execute(
                """
                INSERT INTO stored_images(
                    image_id, user_id, filename, mime_type, size_bytes, image_blob,
                    image_category, detection_id, report_id, image_variant,
                    sha256, source_key, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    image_id,
                    owner,
                    safe_filename,
                    mime_type,
                    len(data),
                    sqlite3.Binary(data),
                    image_category,
                    detection_id,
                    report_id,
                    image_variant,
                    checksum,
                    source_key,
                    created_at,
                ),
            )
            conn.commit()
            return {
                "image_id": image_id,
                "user_id": owner,
                "filename": safe_filename,
                "mime_type": mime_type,
                "size_bytes": len(data),
                "image_category": image_category,
                "detection_id": detection_id,
                "report_id": report_id,
                "image_variant": image_variant,
                "sha256": checksum,
                "created_at": created_at,
                "created": True,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_image(
        self,
        image_id: str,
        user_id: str | int,
    ) -> dict[str, Any] | None:
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute(
                """
                SELECT image_id, user_id, filename, mime_type, size_bytes,
                       image_category, detection_id, report_id, image_variant,
                       sha256, created_at
                FROM stored_images
                WHERE image_id = ? AND user_id = ?
                """,
                (image_id, str(user_id)),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_image_bytes(self, image_id: str, user_id: str | int) -> bytes | None:
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute(
                """
                SELECT image_blob FROM stored_images
                WHERE image_id = ? AND user_id = ?
                """,
                (image_id, str(user_id)),
            ).fetchone()
            return bytes(row["image_blob"]) if row else None
        finally:
            conn.close()

    def get_detection_image(
        self,
        user_id: str | int,
        detection_id: str,
        image_variant: str,
    ) -> dict[str, Any] | None:
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute(
                """
                SELECT image_id, filename, mime_type, size_bytes, image_blob
                FROM stored_images
                WHERE user_id = ? AND detection_id = ?
                  AND image_category = 'upload' AND image_variant = ?
                """,
                (str(user_id), detection_id, image_variant),
            ).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["image_blob"] = bytes(result["image_blob"])
            return result
        finally:
            conn.close()

    def get_user_images(
        self,
        user_id: str | int,
        *,
        limit: int = 50,
        offset: int = 0,
        image_category: str | None = None,
    ) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        if offset < 0:
            raise ValueError("offset must not be negative.")
        if image_category is not None and image_category not in self.IMAGE_CATEGORIES:
            raise ValueError("Unsupported image category.")
        where = "user_id = ?"
        values: list[Any] = [str(user_id)]
        if image_category is not None:
            where += " AND image_category = ?"
            values.append(image_category)
        conn = get_db_connection(self.db_path)
        try:
            rows = conn.execute(
                f"""
                SELECT image_id, user_id, filename, mime_type, size_bytes,
                       image_category, detection_id, report_id, image_variant,
                       sha256, created_at
                FROM stored_images
                WHERE {where}
                ORDER BY created_at DESC, image_id DESC
                LIMIT ? OFFSET ?
                """,
                [*values, limit, offset],
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def get_report_images(
        self,
        user_id: str | int,
        report_id: str,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100.")
        conn = get_db_connection(self.db_path)
        try:
            rows = conn.execute(
                """
                SELECT image_id, user_id, filename, mime_type, size_bytes,
                       image_category, detection_id, report_id, image_variant,
                       sha256, created_at
                FROM stored_images
                WHERE user_id = ? AND report_id = ?
                  AND image_category IN ('camera_proof', 'report_proof')
                ORDER BY created_at DESC, image_id DESC
                LIMIT ?
                """,
                (str(user_id), report_id, limit),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def delete_image(self, image_id: str, user_id: str | int) -> bool:
        conn = get_db_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                """
                DELETE FROM stored_images
                WHERE image_id = ? AND user_id = ?
                  AND NOT EXISTS (
                      SELECT 1 FROM detection_proofs
                      WHERE stored_image_id = stored_images.image_id
                  )
                """,
                (image_id, str(user_id)),
            )
            conn.commit()
            return cursor.rowcount == 1
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def delete_detection_run(
        self,
        detection_id: str,
        user_id: str | int,
    ) -> bool:
        conn = get_db_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                """
                DELETE FROM image_detection_runs
                WHERE detection_id = ? AND user_id = ?
                """,
                (detection_id, str(user_id)),
            )
            conn.commit()
            return cursor.rowcount == 1
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def verify_image_integrity(
        self,
        image_id: str,
        user_id: str | int,
    ) -> bool:
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute(
                """
                SELECT image_blob, size_bytes, sha256
                FROM stored_images
                WHERE image_id = ? AND user_id = ?
                """,
                (image_id, str(user_id)),
            ).fetchone()
            if row is None:
                return False
            data = bytes(row["image_blob"])
            return (
                len(data) == row["size_bytes"]
                and hashlib.sha256(data).hexdigest() == row["sha256"]
            )
        finally:
            conn.close()
