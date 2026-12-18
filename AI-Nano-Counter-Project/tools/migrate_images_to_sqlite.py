from __future__ import annotations

import argparse
import hashlib
import mimetypes
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from config.database import load_database_config
from models.database import get_db_connection, init_image_storage_schema
from services.image_storage_service import (
    ImageStorageError,
    ImageStorageService,
)


@dataclass
class MigrationSummary:
    successful: int = 0
    failed: int = 0
    skipped: int = 0


def _configured_path(variable: str, default: str) -> Path:
    value = os.getenv(variable, default)
    path = Path(os.path.expanduser(value))
    return path if path.is_absolute() else ROOT / path


def _source_key(path: Path, category: str) -> str:
    stable_source = f"{category}\0{path.resolve()}"
    return hashlib.sha256(stable_source.encode("utf-8")).hexdigest()


def _read_image(path: Path, service: ImageStorageService) -> tuple[bytes, str]:
    if path.stat().st_size > service.max_image_bytes:
        raise ImageStorageError("The source image exceeds the configured size limit.")
    image_bytes = path.read_bytes()
    mime_type = mimetypes.guess_type(path.name)[0]
    if mime_type is None:
        raise ImageStorageError("The source filename has an unsupported image type.")
    service.validate_image_bytes(path.name, mime_type, image_bytes)
    return image_bytes, mime_type


def _analytics_owner(
    analytics_path: Path,
    detection_id: str,
) -> tuple[str, str] | None:
    if not analytics_path.is_file():
        return None
    with sqlite3.connect(analytics_path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "detections" not in tables:
            return None
        prefix = f"{detection_id}_"
        rows = conn.execute(
            """
            SELECT DISTINCT user_id, image_name
            FROM detections
            WHERE substr(image_name, 1, ?) = ?
            """,
            (len(prefix), prefix),
        ).fetchall()
    owners = {str(row[0]) for row in rows if row[0] is not None}
    names = {str(row[1]) for row in rows if row[1]}
    if len(owners) != 1 or len(names) != 1:
        return None
    return next(iter(owners)), next(iter(names))


def _migrate_detection_file(
    path: Path,
    variant: str,
    analytics_path: Path,
    service: ImageStorageService,
    apply: bool,
) -> str:
    if not re.fullmatch(r"[a-f0-9]{32}", path.stem):
        return "skipped"
    mapped_owner = _analytics_owner(analytics_path, path.stem)
    if mapped_owner is None:
        return "skipped"

    image_bytes, mime_type = _read_image(path, service)
    user_id, analytics_image_name = mapped_owner
    if not apply:
        return "successful"

    service.create_detection_run(
        path.stem,
        user_id,
        analytics_image_name,
    )
    saved = service.save_image(
        user_id,
        image_bytes,
        path.name,
        mime_type,
        "upload",
        detection_id=path.stem,
        image_variant=variant,
        source_key=_source_key(path, f"upload:{variant}"),
    )
    if (
        saved["size_bytes"] != len(image_bytes)
        or saved["sha256"] != hashlib.sha256(image_bytes).hexdigest()
        or not service.verify_image_integrity(saved["image_id"], user_id)
        or service.get_image_bytes(saved["image_id"], user_id) != image_bytes
    ):
        raise ImageStorageError("Stored bytes did not match the source image.")
    return "skipped" if not saved["created"] else "successful"


def _resolve_proof_file(proof_folder: Path, session_id: str, image_path: str) -> Path | None:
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
    root = proof_folder.resolve()
    unresolved_folder = root / session_id
    unresolved_file = unresolved_folder / parts[2]
    if unresolved_folder.is_symlink() or unresolved_file.is_symlink():
        return None
    folder = unresolved_folder.resolve()
    candidate = unresolved_file.resolve()
    if (
        folder.parent != root
        or folder.name != session_id
        or candidate.parent != folder
        or candidate.name != parts[2]
        or not candidate.is_file()
    ):
        return None
    return candidate


def _migrate_camera_proofs(
    db_path: Path,
    proof_folder: Path,
    service: ImageStorageService,
    apply: bool,
) -> MigrationSummary:
    summary = MigrationSummary()
    if not db_path.is_file():
        return summary
    conn = get_db_connection(db_path)
    try:
        existing_tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if not {"detection_proofs", "camera_sessions"}.issubset(existing_tables):
            return summary
        proof_columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(detection_proofs)"
            ).fetchall()
        }
        stored_image_field = (
            "p.stored_image_id" if "stored_image_id" in proof_columns
            else "NULL AS stored_image_id"
        )
        rows = conn.execute(
            f"""
            SELECT p.id, p.session_id, p.image_path, {stored_image_field},
                   s.user_id
            FROM detection_proofs p
            JOIN camera_sessions s ON s.session_id = p.session_id
            ORDER BY p.id
            """
        ).fetchall()
    finally:
        conn.close()

    for row in rows:
        if row["stored_image_id"]:
            summary.skipped += 1
            continue
        source = _resolve_proof_file(
            proof_folder,
            row["session_id"],
            row["image_path"],
        )
        if source is None:
            summary.failed += 1
            continue
        saved = None
        try:
            image_bytes, mime_type = _read_image(source, service)
            if not apply:
                summary.successful += 1
                continue
            saved = service.save_image(
                row["user_id"],
                image_bytes,
                source.name,
                mime_type,
                "camera_proof",
                report_id=row["session_id"],
                image_variant="proof",
                source_key=hashlib.sha256(
                    f"camera-proof\0{row['id']}".encode("utf-8")
                ).hexdigest(),
            )
            if (
                saved["size_bytes"] != len(image_bytes)
                or saved["sha256"] != hashlib.sha256(image_bytes).hexdigest()
                or not service.verify_image_integrity(
                    saved["image_id"],
                    row["user_id"],
                )
                or service.get_image_bytes(
                    saved["image_id"],
                    row["user_id"],
                ) != image_bytes
            ):
                raise ImageStorageError(
                    "Stored bytes did not match the source proof."
                )
            conn = get_db_connection(db_path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                cursor = conn.execute(
                    """
                    UPDATE detection_proofs
                    SET stored_image_id = ?
                    WHERE id = ? AND stored_image_id IS NULL
                    """,
                    (saved["image_id"], row["id"]),
                )
                updated = cursor.rowcount
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
            if updated == 1:
                summary.successful += 1
            else:
                summary.skipped += 1
        except (ImageStorageError, OSError, sqlite3.Error, ValueError):
            if saved is not None and saved.get("created"):
                service.delete_image(saved["image_id"], row["user_id"])
            summary.failed += 1
    return summary


def migrate_images(
    *,
    db_path: Path,
    analytics_path: Path,
    upload_folders: list[Path],
    output_folders: list[Path],
    proof_folder: Path,
    max_image_bytes: int,
    apply: bool = False,
) -> MigrationSummary:
    if os.getenv("STORAGE_MODE", "local").strip().lower() != "local":
        raise RuntimeError(
            "Image import is restricted to local SQLite mode; Supabase data is not imported."
        )
    if load_database_config().cloud_enabled:
        raise RuntimeError(
            "Image import cannot run while the Supabase database is enabled."
        )
    if apply:
        init_image_storage_schema(db_path)

    service = ImageStorageService(
        db_path=db_path,
        max_image_bytes=max_image_bytes,
        storage_mode="local",
    )
    summary = MigrationSummary()
    for folders, variant in (
        (upload_folders, "original"),
        (output_folders, "processed"),
    ):
        for folder in folders:
            if not folder.is_dir():
                continue
            try:
                root = folder.resolve()
                paths = sorted(folder.iterdir())
            except OSError:
                summary.failed += 1
                continue
            for path in paths:
                try:
                    if path.is_symlink():
                        summary.skipped += 1
                        continue
                    resolved = path.resolve(strict=True)
                except OSError:
                    summary.failed += 1
                    continue
                if resolved.parent != root or not resolved.is_file():
                    continue
                try:
                    result = _migrate_detection_file(
                        resolved,
                        variant,
                        analytics_path,
                        service,
                        apply,
                    )
                except (ImageStorageError, OSError, sqlite3.Error, ValueError):
                    summary.failed += 1
                    continue
                setattr(summary, result, getattr(summary, result) + 1)

    proof_summary = _migrate_camera_proofs(
        db_path,
        proof_folder,
        service,
        apply,
    )
    summary.successful += proof_summary.successful
    summary.failed += proof_summary.failed
    summary.skipped += proof_summary.skipped
    return summary


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Import legacy local image files into SQLite BLOB storage."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write BLOBs and metadata; without this flag, only validate and count.",
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=_configured_path("SQLITE_DATABASE_PATH", "database/app.db"),
    )
    parser.add_argument(
        "--analytics-database",
        type=Path,
        default=_configured_path("ANALYTICS_DATABASE_PATH", "analytics.db"),
    )
    parser.add_argument(
        "--upload-folder",
        type=Path,
        action="append",
        help="Image upload folder; may be supplied more than once.",
    )
    parser.add_argument(
        "--output-folder",
        type=Path,
        action="append",
        help="Annotated output folder; may be supplied more than once.",
    )
    parser.add_argument(
        "--proof-folder",
        type=Path,
        default=_configured_path(
            "CAMERA_PROOF_FOLDER",
            "static/camera_proofs",
        ),
    )
    parser.add_argument(
        "--max-image-bytes",
        type=int,
        default=int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024))),
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    upload_folders = args.upload_folder or [
        _configured_path("UPLOAD_FOLDER", "instance/uploads/images"),
        ROOT / "static" / "uploads",
        ROOT / "static" / "uploads" / "images",
    ]
    output_folders = args.output_folder or [
        _configured_path("OUTPUT_FOLDER", "instance/output"),
        ROOT / "static" / "output",
    ]
    summary = migrate_images(
        db_path=args.database,
        analytics_path=args.analytics_database,
        upload_folders=upload_folders,
        output_folders=output_folders,
        proof_folder=args.proof_folder,
        max_image_bytes=args.max_image_bytes,
        apply=args.apply,
    )
    mode = "applied" if args.apply else "dry-run"
    print(
        f"Image migration {mode}: successful={summary.successful}, "
        f"failed={summary.failed}, skipped={summary.skipped}."
    )


if __name__ == "__main__":
    main()
