"""Persistent storage helpers for live camera sessions and proof images."""

from __future__ import annotations

import json
import logging
import math
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from models.database import DEFAULT_DB_PATH, get_db_connection

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def normalize_class_name(value: object) -> str:
    return " ".join(str(value).replace("_", " ").casefold().split())


def format_ist_timestamp(value: str | None) -> str:
    if not value:
        return ""
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(IST).strftime("%d-%m-%Y %I:%M:%S %p IST")


def _parse_timestamp(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc)


def intersection_over_union(
    left: tuple[float, float, float, float],
    right: tuple[float, float, float, float],
) -> float:
    x1 = max(left[0], right[0])
    y1 = max(left[1], right[1])
    x2 = min(left[2], right[2])
    y2 = min(left[3], right[3])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    left_area = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
    right_area = max(0.0, right[2] - right[0]) * max(0.0, right[3] - right[1])
    union = left_area + right_area - intersection
    return intersection / union if union else 0.0


def _recount_unique_objects(
    records: Iterable[Mapping[str, Any]],
) -> dict[str, int]:
    identities: dict[str, list[dict[str, Any]]] = {}
    tracked_identities: dict[tuple[str, str], dict[str, Any]] = {}
    previous_frame: str | None = None
    used_fallback_ids: set[int] = set()
    used_tracking_ids: set[tuple[str, str]] = set()
    next_identity_id = 0

    for record in records:
        label = normalize_class_name(record["class_name"])
        captured_at = record["detected_at"]
        if captured_at != previous_frame:
            used_fallback_ids.clear()
            used_tracking_ids.clear()
            previous_frame = captured_at

        tracking_id = record["tracking_id"]
        tracking_key = (
            (label, str(tracking_id)) if tracking_id is not None else None
        )
        if tracking_key is not None and tracking_key in used_tracking_ids:
            continue

        bbox = (
            float(record["x1"]),
            float(record["y1"]),
            float(record["x2"]),
            float(record["y2"]),
        )
        timestamp = _parse_timestamp(captured_at)
        # ByteTrack IDs are session-scoped, so a known ID survives box drift.
        identity = (
            tracked_identities.get(tracking_key)
            if tracking_key is not None
            else None
        )

        if identity is None:
            best_iou = 0.3
            for candidate in identities.get(label, []):
                if candidate["id"] in used_fallback_ids:
                    continue
                age = (timestamp - candidate["last_seen_at"]).total_seconds()
                if age < 0 or age > 5.0:
                    continue
                overlap = intersection_over_union(bbox, candidate["bbox"])
                if overlap >= best_iou:
                    best_iou = overlap
                    identity = candidate

        if identity is None:
            identity = {
                "id": next_identity_id,
                "bbox": bbox,
                "last_seen_at": timestamp,
            }
            next_identity_id += 1
            identities.setdefault(label, []).append(identity)

        identity["bbox"] = bbox
        identity["last_seen_at"] = timestamp
        used_fallback_ids.add(identity["id"])
        if tracking_key is not None:
            tracked_identities[tracking_key] = identity
            used_tracking_ids.add(tracking_key)

    return {
        label: len(class_identities)
        for label, class_identities in identities.items()
    }


def cleanup_expired_camera_data(
    proof_folder: str | Path,
    db_path: str = DEFAULT_DB_PATH,
    retention_days: int = 30,
) -> dict[str, int]:
    if retention_days < 1:
        raise ValueError("retention_days must be at least one.")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat(
        timespec="milliseconds"
    )
    cutoff_epoch = datetime.fromisoformat(cutoff).timestamp()
    proof_root = Path(proof_folder).resolve()
    proof_root.mkdir(parents=True, exist_ok=True)
    conn = get_db_connection(db_path)
    expired_paths: list[str] = []
    expired_sessions: list[str] = []
    expired_report_files = 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        expired_sessions = [
            row["session_id"]
            for row in conn.execute(
                """
                SELECT session_id FROM camera_sessions
                WHERE status != 'running' AND datetime(created_at) < datetime(?)
                """,
                (cutoff,),
            ).fetchall()
        ]
        expired_proofs = conn.execute(
            """
            SELECT p.id, p.session_id, p.image_path
            FROM detection_proofs p
            WHERE p.session_id NOT IN (
                    SELECT session_id FROM camera_sessions WHERE status = 'running'
               )
              AND (
                   datetime(p.created_at) < datetime(?)
               OR p.session_id IN (
                    SELECT session_id FROM camera_sessions
                    WHERE status != 'running' AND datetime(created_at) < datetime(?)
               )
              )
            """,
            (cutoff, cutoff),
        ).fetchall()
        expired_paths = [row["image_path"] for row in expired_proofs]
        if expired_proofs:
            conn.executemany(
                "DELETE FROM detection_proofs WHERE id = ?",
                [(row["id"],) for row in expired_proofs],
            )
        if expired_sessions:
            conn.executemany(
                "DELETE FROM camera_sessions WHERE session_id = ? AND status != 'running'",
                [(session_id,) for session_id in expired_sessions],
            )
            conn.executemany(
                "DELETE FROM stored_reports WHERE session_id = ?",
                [(session_id,) for session_id in expired_sessions],
            )
        expired_report_files = conn.execute(
            "DELETE FROM stored_reports WHERE datetime(created_at) < datetime(?)",
            (cutoff,),
        ).rowcount
        retained_session_ids = {
            row["session_id"]
            for row in conn.execute(
                "SELECT session_id FROM camera_sessions"
            ).fetchall()
        }
        remaining_proofs = {
            row["image_path"]
            for row in conn.execute(
                "SELECT image_path FROM detection_proofs"
            ).fetchall()
        }
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    def safe_session_folder(session_id: str) -> Path | None:
        unresolved = proof_root / session_id
        if unresolved.is_symlink():
            return None
        folder = unresolved.resolve()
        if folder.parent != proof_root or folder.name != session_id:
            return None
        return folder

    removed_files = 0
    for relative_path in expired_paths:
        parts = relative_path.split("/") if isinstance(relative_path, str) else []
        if len(parts) != 3 or parts[0] != "camera_proofs":
            continue
        folder = safe_session_folder(parts[1])
        if folder is None:
            continue
        unresolved_image = folder / parts[2]
        if unresolved_image.is_symlink():
            continue
        image = unresolved_image.resolve()
        if image.parent != folder or image.name != parts[2]:
            continue
        try:
            image.unlink(missing_ok=True)
            removed_files += 1
        except OSError:
            logger.exception("Could not delete expired camera proof %s", image)

    for session_id in expired_sessions:
        folder = safe_session_folder(session_id)
        if folder is None or not folder.is_dir():
            continue
        for image in folder.iterdir():
            if image.is_file() and not image.is_symlink():
                try:
                    image.unlink()
                    removed_files += 1
                except OSError:
                    logger.exception("Could not delete expired session proof %s", image)
        try:
            folder.rmdir()
        except OSError:
            logger.warning("Expired proof folder is not empty: %s", folder)

    orphaned_files = 0
    for folder in proof_root.iterdir():
        if not folder.is_dir() or folder.is_symlink() or folder.name in retained_session_ids:
            continue
        if folder.parent != proof_root:
            continue
        for image in folder.iterdir():
            if not image.is_file() or image.is_symlink():
                continue
            relative_path = f"camera_proofs/{folder.name}/{image.name}"
            if relative_path in remaining_proofs:
                continue
            try:
                if image.stat().st_mtime < cutoff_epoch:
                    image.unlink()
                    orphaned_files += 1
            except OSError:
                logger.exception("Could not clean orphaned camera proof %s", image)
        try:
            folder.rmdir()
        except OSError:
            pass

    return {
        "sessions": len(expired_sessions),
        "proof_records": len(expired_paths),
        "files": removed_files + orphaned_files,
        "report_files": expired_report_files,
    }


def _append_date_filters(
    where: list[str],
    values: list[Any],
    column: str,
    start_date: str,
    end_date: str,
) -> None:
    try:
        parsed_start = date.fromisoformat(start_date) if start_date else None
    except ValueError:
        parsed_start = None
    try:
        parsed_end = date.fromisoformat(end_date) if end_date else None
    except ValueError:
        parsed_end = None
    if parsed_start is not None:
        where.append(f"{column} >= ?")
        local_start = datetime.combine(
            parsed_start,
            datetime_time.min,
            tzinfo=IST,
        )
        values.append(local_start.astimezone(timezone.utc).isoformat(timespec="seconds"))
    if parsed_end is not None:
        where.append(f"{column} < ?")
        local_end = datetime.combine(
            parsed_end + timedelta(days=1),
            datetime_time.min,
            tzinfo=IST,
        )
        values.append(local_end.astimezone(timezone.utc).isoformat(timespec="seconds"))


def create_camera_session(
    user_id: str | int,
    db_path: str = DEFAULT_DB_PATH,
) -> dict[str, str]:
    new_session = {
        "session_id": str(uuid4()),
        "user_id": str(user_id),
        "started_at": utc_now(),
        "status": "running",
    }
    conn = get_db_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        sequence = conn.execute(
            """
            SELECT next_number
            FROM camera_report_sequence
            WHERE singleton = 1
            """
        ).fetchone()
        if sequence is None:
            raise RuntimeError("The camera report sequence is not initialized.")
        report_number = int(sequence["next_number"])
        new_session["public_report_id"] = f"REPORT-{report_number:03d}"
        conn.execute(
            """
            UPDATE camera_report_sequence
            SET next_number = ?
            WHERE singleton = 1
            """,
            (report_number + 1,),
        )
        conn.execute(
            """
            INSERT INTO camera_sessions(
                session_id, public_report_id, user_id, started_at, created_at, status
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                new_session["session_id"],
                new_session["public_report_id"],
                new_session["user_id"],
                new_session["started_at"],
                new_session["started_at"],
                new_session["status"],
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return new_session


def finish_camera_session(
    session_id: str,
    status: str = "completed",
    db_path: str = DEFAULT_DB_PATH,
) -> None:
    if status not in {"completed", "interrupted", "error"}:
        raise ValueError(f"Unsupported final camera session status: {status}")
    conn = get_db_connection(db_path)
    try:
        conn.execute(
            """
            UPDATE camera_sessions
            SET status = ?, ended_at = ?
            WHERE session_id = ? AND status = 'running'
            """,
            (status, utc_now(), session_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_camera_session(
    session_id: str,
    user_id: str | int,
    db_path: str = DEFAULT_DB_PATH,
) -> dict[str, Any] | None:
    conn = get_db_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT s.*
            FROM camera_sessions s
            WHERE s.session_id = ? AND s.user_id = ?
            """,
            (session_id, str(user_id)),
        ).fetchone()
        report = dict(row) if row else None
    finally:
        conn.close()
    if report is not None:
        report["total_unique_objects"] = sum(
            item["unique_count"] for item in get_session_counts(session_id, db_path)
        )
    return report


def list_camera_sessions(
    user_id: str | int,
    *,
    search: str = "",
    start_date: str = "",
    end_date: str = "",
    status: str = "",
    session_id: str = "",
    limit: int = 20,
    offset: int = 0,
    db_path: str = DEFAULT_DB_PATH,
) -> tuple[list[dict[str, Any]], int]:
    where = ["s.user_id = ?"]
    values: list[Any] = [str(user_id)]
    if search:
        where.append("(s.session_id LIKE ? OR s.public_report_id LIKE ?)")
        values.extend((f"%{search}%", f"%{search}%"))
    _append_date_filters(where, values, "s.started_at", start_date, end_date)
    if status in {"running", "completed", "interrupted", "error"}:
        where.append("s.status = ?")
        values.append(status)
    if session_id:
        where.append("s.session_id = ?")
        values.append(session_id)

    where_clause = " AND ".join(where)
    conn = get_db_connection(db_path)
    try:
        total = conn.execute(
            f"SELECT COUNT(*) FROM camera_sessions s WHERE {where_clause}",
            values,
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT
                s.*,
                COALESCE(SUM(c.unique_count), 0) AS total_unique_objects,
                (SELECT COUNT(*) FROM detection_proofs p
                 WHERE p.session_id = s.session_id) AS proof_count
            FROM camera_sessions s
            LEFT JOIN camera_session_counts c ON c.session_id = s.session_id
            WHERE {where_clause}
            GROUP BY s.session_id
            ORDER BY s.started_at DESC
            LIMIT ? OFFSET ?
            """,
            [*values, limit, offset],
        ).fetchall()
        return [dict(row) for row in rows], int(total)
    finally:
        conn.close()


def list_session_filters(
    user_id: str | int,
    db_path: str = DEFAULT_DB_PATH,
) -> list[dict[str, str]]:
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT session_id, public_report_id, started_at
            FROM camera_sessions
            WHERE user_id = ?
            ORDER BY started_at DESC
            """,
            (str(user_id),),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_session_counts(
    session_id: str,
    db_path: str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
                class_name, unique_count, tracked_count,
                fallback_count, raw_event_count
            FROM camera_session_counts
            WHERE session_id = ?
            ORDER BY unique_count DESC, class_name COLLATE NOCASE
            """,
            (session_id,),
        ).fetchall()
        identity_rows = conn.execute(
            """
            SELECT detected_at, class_name, x1, y1, x2, y2, tracking_id
            FROM detection_records
            WHERE session_id = ?
            ORDER BY detected_at, id
            """,
            (session_id,),
        ).fetchall()
        unique_by_class = _recount_unique_objects(identity_rows)
        counts = []
        for row in rows:
            item = dict(row)
            item["unique_count"] = unique_by_class.get(item["class_name"], 0)
            item["unique_person_estimate"] = (
                item["unique_count"] if item["class_name"] == "person" else 0
            )
            item["tracker_id_count"] = item["tracked_count"]
            item["detection_observations"] = item["raw_event_count"]
            counts.append(item)
        return counts
    finally:
        conn.close()


def get_session_average_confidences(
    session_id: str,
    db_path: str = DEFAULT_DB_PATH,
) -> dict[str, float]:
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT class_name, AVG(confidence) AS average_confidence
            FROM detection_records
            WHERE session_id = ?
            GROUP BY class_name
            """,
            (session_id,),
        ).fetchall()
        return {
            row["class_name"]: float(row["average_confidence"])
            for row in rows
            if row["average_confidence"] is not None
        }
    finally:
        conn.close()


def list_session_proofs(
    session_id: str,
    user_id: str | int,
    db_path: str = DEFAULT_DB_PATH,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    conn = get_db_connection(db_path)
    try:
        query = """
            SELECT
                p.id, p.session_id, p.image_path, p.stored_image_id, p.captured_at,
                s.public_report_id, p.labels_json
            FROM detection_proofs p
            JOIN camera_sessions s ON s.session_id = p.session_id
            WHERE p.session_id = ? AND s.user_id = ?
            ORDER BY p.captured_at DESC
        """
        values: tuple[Any, ...] = (session_id, str(user_id))
        if limit is not None:
            query += " LIMIT ?"
            values = (*values, max(0, limit))
        rows = conn.execute(query, values).fetchall()
        proofs = []
        for row in rows:
            proof = dict(row)
            metadata = json.loads(proof.pop("labels_json"))
            proof["labels"] = metadata.get("counts", {})
            proof["detections"] = metadata.get("detections", [])
            proof["public_report_id"] = metadata.get(
                "public_report_id", proof["public_report_id"]
            )
            proofs.append(proof)
        return proofs
    finally:
        conn.close()


def count_session_proofs(
    session_id: str,
    user_id: str | int,
    db_path: str = DEFAULT_DB_PATH,
) -> int:
    conn = get_db_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT COUNT(*)
            FROM detection_proofs p
            JOIN camera_sessions s ON s.session_id = p.session_id
            WHERE p.session_id = ? AND s.user_id = ?
            """,
            (session_id, str(user_id)),
        ).fetchone()
        return int(row[0])
    finally:
        conn.close()


def list_user_proofs(
    user_id: str | int,
    *,
    session_id: str = "",
    search: str = "",
    start_date: str = "",
    end_date: str = "",
    limit: int = 36,
    offset: int = 0,
    db_path: str = DEFAULT_DB_PATH,
) -> tuple[list[dict[str, Any]], int]:
    where = ["s.user_id = ?"]
    values: list[Any] = [str(user_id)]
    if session_id:
        where.append("p.session_id = ?")
        values.append(session_id)
    if search:
        where.append("p.session_id LIKE ?")
        values.append(f"%{search}%")
    _append_date_filters(where, values, "p.captured_at", start_date, end_date)
    where_clause = " AND ".join(where)

    conn = get_db_connection(db_path)
    try:
        total = conn.execute(
            f"""
            SELECT COUNT(*)
            FROM detection_proofs p
            JOIN camera_sessions s ON s.session_id = p.session_id
            WHERE {where_clause}
            """,
            values,
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            SELECT
                p.id, p.session_id, p.image_path, p.stored_image_id, p.captured_at,
                s.public_report_id, p.labels_json
            FROM detection_proofs p
            JOIN camera_sessions s ON s.session_id = p.session_id
            WHERE {where_clause}
            ORDER BY p.captured_at DESC
            LIMIT ? OFFSET ?
            """,
            [*values, limit, offset],
        ).fetchall()
        proofs = []
        for row in rows:
            proof = dict(row)
            metadata = json.loads(proof.pop("labels_json"))
            proof["labels"] = metadata.get("counts", {})
            proof["detections"] = metadata.get("detections", [])
            proof["public_report_id"] = metadata.get(
                "public_report_id", proof["public_report_id"]
            )
            proofs.append(proof)
        return proofs, int(total)
    finally:
        conn.close()


def record_detection_events(
    session_id: str,
    detections: list[dict[str, Any]],
    db_path: str = DEFAULT_DB_PATH,
) -> bool:
    return record_detection_batch(
        session_id,
        [(utc_now(), detections)],
        db_path,
    )


def record_detection_batch(
    session_id: str,
    frames: list[tuple[str, list[dict[str, Any]]]],
    db_path: str = DEFAULT_DB_PATH,
) -> bool:
    frames = [
        (captured_at, detections)
        for captured_at, detections in frames
        if detections
    ]
    if not frames:
        return False

    newly_tracked = False
    raw_by_class: Counter[str] = Counter()
    unique_by_class: Counter[str] = Counter()
    tracked_by_class: Counter[str] = Counter()
    fallback_by_class: Counter[str] = Counter()
    detection_rows = []
    conn = get_db_connection(db_path)
    try:
        with conn:
            session_row = conn.execute(
                "SELECT status FROM camera_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if session_row is None or session_row["status"] != "running":
                raise RuntimeError("The camera session is no longer active.")

            for captured_at, detections in frames:
                frame_timestamp = _parse_timestamp(captured_at)
                used_fallback_ids: set[str] = set()
                used_tracking_ids: set[str] = set()
                for detection in detections:
                    label = normalize_class_name(detection["class_name"])
                    confidence = float(detection["confidence"])
                    if not math.isfinite(confidence) or not 0 <= confidence <= 1:
                        raise ValueError("Detection confidence must be between zero and one.")
                    x1, y1, x2, y2 = (
                        float(value) for value in detection["bbox"]
                    )
                    if not all(math.isfinite(value) for value in (x1, y1, x2, y2)):
                        raise ValueError("Detection bounding-box coordinates must be finite.")
                    bbox = (x1, y1, x2, y2)
                    class_id = detection.get("class_id")
                    class_id = int(class_id) if class_id is not None else None
                    tracking_id = detection.get("tracking_id")
                    tracking_id = (
                        str(tracking_id) if tracking_id is not None else None
                    )
                    tracking_key = (
                        f"{label}\x1f{tracking_id}"
                        if tracking_id is not None
                        else None
                    )
                    if tracking_key is not None and tracking_key in used_tracking_ids:
                        continue
                    if tracking_key is not None:
                        used_tracking_ids.add(tracking_key)

                    unique_counted = 0
                    tracker_id_already_seen = False
                    if tracking_id is not None:
                        inserted = conn.execute(
                            """
                            INSERT OR IGNORE INTO tracked_objects(
                                session_id, tracking_id, class_name, first_seen_at
                            )
                            VALUES (?, ?, ?, ?)
                            """,
                            (session_id, tracking_key, label, captured_at),
                        )
                        tracker_id_already_seen = inserted.rowcount == 0
                        if inserted.rowcount == 1:
                            tracked_by_class[label] += 1
                    identity_id = None
                    if tracking_key is not None:
                        alias = conn.execute(
                            """
                            SELECT a.identity_id, o.last_seen_at
                            FROM camera_track_aliases a
                            JOIN fallback_objects o
                              ON o.session_id = a.session_id
                             AND o.fallback_id = a.identity_id
                            WHERE a.session_id = ? AND a.class_name = ?
                              AND a.tracking_id = ?
                            """,
                            (session_id, label, tracking_key),
                        ).fetchone()
                        if alias is not None:
                            alias_age_seconds = (
                                frame_timestamp
                                - _parse_timestamp(alias["last_seen_at"])
                            ).total_seconds()
                            # A known session ID remains authoritative after gaps.
                            if tracker_id_already_seen:
                                identity_id = alias["identity_id"]
                            elif 0 <= alias_age_seconds <= 5.0:
                                identity_id = alias["identity_id"]

                    if identity_id is None:
                        candidates = conn.execute(
                            """
                            SELECT fallback_id, x1, y1, x2, y2, last_seen_at
                            FROM fallback_objects
                            WHERE session_id = ? AND class_name = ?
                            """,
                            (session_id, label),
                        ).fetchall()
                        best_candidate = None
                        best_iou = 0.3
                        for candidate in candidates:
                            fallback_id = candidate["fallback_id"]
                            if fallback_id in used_fallback_ids:
                                continue
                            age = (
                                frame_timestamp
                                - _parse_timestamp(candidate["last_seen_at"])
                            ).total_seconds()
                            if age < 0 or age > 5.0:
                                continue
                            overlap = intersection_over_union(
                                bbox,
                                (
                                    candidate["x1"],
                                    candidate["y1"],
                                    candidate["x2"],
                                    candidate["y2"],
                                ),
                            )
                            if overlap >= best_iou:
                                best_iou = overlap
                                best_candidate = fallback_id

                        if best_candidate is None:
                            identity_id = str(uuid4())
                            conn.execute(
                                """
                                INSERT INTO fallback_objects(
                                    session_id, fallback_id, class_name,
                                    x1, y1, x2, y2, last_seen_at
                                )
                                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    session_id,
                                    identity_id,
                                    label,
                                    x1,
                                    y1,
                                    x2,
                                    y2,
                                    captured_at,
                                ),
                            )
                            unique_counted = 1
                            unique_by_class[label] += 1
                            if tracking_id is None:
                                fallback_by_class[label] += 1
                            newly_tracked = True
                        else:
                            identity_id = best_candidate

                    if tracking_key is not None:
                        conn.execute(
                            """
                            INSERT INTO camera_track_aliases(
                                session_id, class_name, tracking_id, identity_id
                            )
                            VALUES (?, ?, ?, ?)
                            ON CONFLICT(session_id, class_name, tracking_id)
                            DO UPDATE SET identity_id = excluded.identity_id
                            """,
                            (session_id, label, tracking_key, identity_id),
                        )

                    conn.execute(
                        """
                        UPDATE fallback_objects
                        SET x1 = ?, y1 = ?, x2 = ?, y2 = ?, last_seen_at = ?
                        WHERE session_id = ? AND fallback_id = ?
                        """,
                        (x1, y1, x2, y2, captured_at, session_id, identity_id),
                    )
                    used_fallback_ids.add(identity_id)

                    detection_rows.append((
                        session_id,
                        captured_at,
                        label,
                        confidence,
                        class_id,
                        x1,
                        y1,
                        x2,
                        y2,
                        tracking_id,
                        unique_counted,
                    ))
                    raw_by_class[label] += 1

            conn.executemany(
                """
                INSERT INTO detection_records(
                    session_id, detected_at, class_name, confidence, class_id,
                    x1, y1, x2, y2, tracking_id, unique_counted
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                detection_rows,
            )
            for label in raw_by_class:
                conn.execute(
                    """
                    INSERT INTO camera_session_counts(
                        session_id, class_name, unique_count, tracked_count,
                        fallback_count, raw_event_count
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id, class_name) DO UPDATE SET
                        unique_count = unique_count + excluded.unique_count,
                        tracked_count = tracked_count + excluded.tracked_count,
                        fallback_count = fallback_count + excluded.fallback_count,
                        raw_event_count = raw_event_count + excluded.raw_event_count
                    """,
                    (
                        session_id,
                        label,
                        unique_by_class[label],
                        tracked_by_class[label],
                        fallback_by_class[label],
                        raw_by_class[label],
                    ),
                )
            conn.execute(
                """
                UPDATE camera_sessions
                SET total_detection_events = total_detection_events + ?
                WHERE session_id = ?
                """,
                (len(detection_rows), session_id),
            )
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return newly_tracked


def save_detection_proof(
    session_id: str,
    image_path: str,
    labels: Counter[str],
    detections: list[dict[str, Any]],
    db_path: str = DEFAULT_DB_PATH,
    captured_at: str | None = None,
    stored_image_id: str | None = None,
) -> int:
    captured_at = captured_at or utc_now()
    conn = get_db_connection(db_path)
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            session = conn.execute(
                """
                SELECT public_report_id
                FROM camera_sessions
                WHERE session_id = ? AND status = 'running'
                """,
                (session_id,),
            ).fetchone()
            if session is None:
                raise RuntimeError("The camera session ended before its proof was saved.")
            if stored_image_id is not None:
                image = conn.execute(
                    """
                    SELECT i.image_id
                    FROM stored_images i
                    JOIN camera_sessions s ON s.session_id = i.report_id
                    WHERE i.image_id = ? AND i.report_id = ?
                      AND i.image_category = 'camera_proof'
                      AND i.user_id = s.user_id
                    """,
                    (stored_image_id, session_id),
                ).fetchone()
                if image is None:
                    raise RuntimeError(
                        "The stored proof image does not belong to this session."
                    )
            cursor = conn.execute(
                """
                INSERT INTO detection_proofs(
                    session_id, image_path, stored_image_id, captured_at,
                    created_at, labels_json
                )
                SELECT ?, ?, ?, ?, ?, ?
                WHERE EXISTS (
                    SELECT 1 FROM camera_sessions
                    WHERE session_id = ? AND status = 'running'
                )
                """,
                (
                    session_id,
                    image_path,
                    stored_image_id,
                    captured_at,
                    captured_at,
                    json.dumps(
                        {
                            "public_report_id": session["public_report_id"],
                            "session_id": session_id,
                            "counts": dict(labels),
                            "detections": [
                                {
                                    "class_name": str(item["class_name"]),
                                    "confidence": float(item["confidence"]),
                                    "tracking_id": item.get("tracking_id"),
                                    "class_id": item.get("class_id"),
                                    "bbox": [
                                        float(value)
                                        for value in item["bbox"]
                                    ],
                                }
                                for item in detections
                            ],
                        },
                        sort_keys=True,
                    ),
                    session_id,
                ),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("The camera session ended before its proof was saved.")
            return int(cursor.lastrowid)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_proof(
    proof_id: int,
    user_id: str | int,
    db_path: str = DEFAULT_DB_PATH,
) -> dict[str, Any] | None:
    conn = get_db_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT
                p.id, p.session_id, p.image_path, p.stored_image_id, p.captured_at,
                s.public_report_id, p.labels_json
            FROM detection_proofs p
            JOIN camera_sessions s ON s.session_id = p.session_id
            WHERE p.id = ? AND s.user_id = ?
            """,
            (proof_id, str(user_id)),
        ).fetchone()
        if row is None:
            return None
        proof = dict(row)
        metadata = json.loads(proof.pop("labels_json"))
        proof["labels"] = metadata.get("counts", {})
        proof["detections"] = metadata.get("detections", [])
        proof["public_report_id"] = metadata.get(
            "public_report_id", proof["public_report_id"]
        )
        return proof
    finally:
        conn.close()


def delete_camera_session(
    session_id: str,
    user_id: str | int,
    db_path: str = DEFAULT_DB_PATH,
) -> tuple[bool, list[str]]:
    conn = get_db_connection(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        proof_rows = conn.execute(
            """
            SELECT p.image_path
            FROM detection_proofs p
            JOIN camera_sessions s ON s.session_id = p.session_id
            WHERE p.session_id = ? AND s.user_id = ?
            """,
            (session_id, str(user_id)),
        ).fetchall()
        conn.execute(
            "DELETE FROM stored_reports WHERE session_id = ? AND user_id = ?",
            (session_id, str(user_id)),
        )
        cursor = conn.execute(
            "DELETE FROM camera_sessions WHERE session_id = ? AND user_id = ?",
            (session_id, str(user_id)),
        )
        conn.commit()
        return cursor.rowcount == 1, [row["image_path"] for row in proof_rows]
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
