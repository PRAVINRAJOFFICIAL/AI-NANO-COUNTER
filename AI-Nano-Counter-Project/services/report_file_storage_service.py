from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from models.database import DEFAULT_DB_PATH, get_db_connection


class ReportFileStorageService:
    REPORT_TYPES = {
        "csv": ("text/csv", ".csv"),
        "pdf": ("application/pdf", ".pdf"),
    }

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH):
        self.db_path = str(db_path)

    def save_report(
        self,
        user_id: str | int,
        session_id: str,
        report_format: str,
        data: bytes,
        report_id: str,
    ) -> dict[str, Any]:
        owner = str(user_id).strip()
        if not owner or not session_id or not report_id:
            raise ValueError("user_id, session_id, and report_id must not be empty.")
        if report_format not in self.REPORT_TYPES:
            raise ValueError("Unsupported report format.")
        if not isinstance(data, bytes) or not data:
            raise ValueError("Report data must contain non-empty bytes.")

        content_type, suffix = self.REPORT_TYPES[report_format]
        filename = f"{Path(report_id).name}{suffix}"
        checksum = hashlib.sha256(data).hexdigest()
        created_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        conn = get_db_connection(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            session = conn.execute(
                "SELECT user_id FROM camera_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if session is not None and session["user_id"] != owner:
                raise PermissionError("The camera report does not belong to this user.")

            existing = conn.execute(
                """
                SELECT user_id FROM stored_reports
                WHERE session_id = ? AND report_format = ?
                """,
                (session_id, report_format),
            ).fetchone()
            if existing is not None and existing["user_id"] != owner:
                raise PermissionError("The stored report belongs to another user.")

            conn.execute(
                """
                INSERT INTO stored_reports(
                    session_id, user_id, report_format, filename, content_type,
                    size_bytes, report_blob, sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, report_format) DO UPDATE SET
                    filename = excluded.filename,
                    content_type = excluded.content_type,
                    size_bytes = excluded.size_bytes,
                    report_blob = excluded.report_blob,
                    sha256 = excluded.sha256,
                    created_at = excluded.created_at
                """,
                (
                    session_id,
                    owner,
                    report_format,
                    filename,
                    content_type,
                    len(data),
                    sqlite3.Binary(data),
                    checksum,
                    created_at,
                ),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return {
            "session_id": session_id,
            "user_id": owner,
            "report_format": report_format,
            "filename": filename,
            "content_type": content_type,
            "size_bytes": len(data),
            "sha256": checksum,
            "created_at": created_at,
        }

    def get_report(
        self,
        user_id: str | int,
        session_id: str,
        report_format: str,
    ) -> dict[str, Any] | None:
        conn = get_db_connection(self.db_path)
        try:
            row = conn.execute(
                """
                SELECT filename, content_type, size_bytes, report_blob, sha256
                FROM stored_reports
                WHERE user_id = ? AND session_id = ? AND report_format = ?
                """,
                (str(user_id), session_id, report_format),
            ).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["report_blob"] = bytes(result["report_blob"])
            return result
        finally:
            conn.close()

    def delete_session_reports(self, session_id: str, user_id: str | int) -> int:
        conn = get_db_connection(self.db_path)
        try:
            cursor = conn.execute(
                "DELETE FROM stored_reports WHERE session_id = ? AND user_id = ?",
                (session_id, str(user_id)),
            )
            conn.commit()
            return cursor.rowcount
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
