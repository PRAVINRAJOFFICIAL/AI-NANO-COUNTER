from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from collections import Counter
from datetime import datetime, timedelta, timezone

from supabase import create_client
from models.camera_reports import intersection_over_union, normalize_class_name


@dataclass(frozen=True)
class DatabaseConfig:
    supabase_url: str
    supabase_anon_key: str
    supabase_service_role_key: str
    database_url: str
    sqlite_path: Path

    @property
    def postgres_enabled(self) -> bool:
        return bool(self.database_url)

    @property
    def cloud_enabled(self) -> bool:
        return (
            os.getenv("STORAGE_MODE", "local").lower() == "supabase"
            and bool(self.supabase_url)
            and bool(self.supabase_service_role_key)
        )


def load_database_config() -> DatabaseConfig:
    return DatabaseConfig(
        supabase_url=os.getenv("SUPABASE_URL", "").rstrip("/"),
        supabase_anon_key=os.getenv("SUPABASE_ANON_KEY", "") or os.getenv("SUPABASE_KEY", ""),
        supabase_service_role_key=os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""),
        database_url=os.getenv("DATABASE_URL", ""),
        sqlite_path=Path(os.getenv("SQLITE_DATABASE_PATH", "database/app.db")),
    )


def _prepare_camera_detection_rows(
    session_id: str,
    user_id: str,
    detections: list[dict],
    detected_at: str,
    seen_tracking_ids: set[tuple[str, str]],
    recent_records: list[dict],
) -> list[dict]:
    candidates = []
    for record in recent_records:
        candidates.append({
            "id": record["id"],
            "class_name": normalize_class_name(record["class_name"]),
            "bbox": (
                float(record["x1"]),
                float(record["y1"]),
                float(record["x2"]),
                float(record["y2"]),
            ),
        })

    rows = []
    used_candidate_ids = set()
    seen_fallback_boxes = set()
    for index, detection in enumerate(detections):
        class_name = normalize_class_name(detection["class_name"])
        bbox = tuple(float(value) for value in detection["bbox"])
        tracking_id = detection.get("tracking_id")
        tracking_key = (
            (class_name, str(tracking_id))
            if tracking_id is not None
            else None
        )
        unique_counted = bool(detection.get("unique_counted", False))

        if tracking_key is not None and tracking_key in seen_tracking_ids:
            unique_counted = False
        else:
            best_candidate = None
            best_overlap = 0.3
            for candidate in candidates:
                candidate_id = candidate["id"]
                if (
                    candidate_id in used_candidate_ids
                    or candidate["class_name"] != class_name
                ):
                    continue
                overlap = intersection_over_union(bbox, candidate["bbox"])
                if overlap >= best_overlap:
                    best_overlap = overlap
                    best_candidate = candidate

            fallback_key = (class_name, bbox)
            if fallback_key in seen_fallback_boxes:
                unique_counted = False
            elif best_candidate is not None:
                used_candidate_ids.add(best_candidate["id"])
                unique_counted = False
            else:
                unique_counted = True
                candidate_id = f"current-{index}"
                candidates.append({
                    "id": candidate_id,
                    "class_name": class_name,
                    "bbox": bbox,
                })
                used_candidate_ids.add(candidate_id)

            if tracking_key is not None:
                seen_tracking_ids.add(tracking_key)
            else:
                seen_fallback_boxes.add(fallback_key)

        rows.append({
            "session_id": session_id,
            "user_id": str(user_id),
            "detected_at": detected_at,
            "class_name": class_name,
            "confidence": detection.get("confidence"),
            "class_id": detection.get("class_id"),
            "x1": bbox[0],
            "y1": bbox[1],
            "x2": bbox[2],
            "y2": bbox[3],
            "tracking_id": tracking_id,
            "unique_counted": unique_counted,
        })
    return rows


class SupabaseDatabase:
    def __init__(self, config: DatabaseConfig | None = None):
        self.config = config or load_database_config()
        if not self.config.supabase_url or not self.config.supabase_service_role_key:
            raise RuntimeError("Supabase REST database credentials are not configured.")
        self.client = create_client(
            self.config.supabase_url,
            self.config.supabase_service_role_key,
        )

    def ensure_profile(self, user_id: str) -> None:
        self.client.table("profiles").upsert(
            {"user_id": str(user_id)},
            on_conflict="user_id",
        ).execute()

    def create_camera_session(self, user_id: str) -> dict:
        from uuid import uuid4

        self.ensure_profile(user_id)
        session_id = str(uuid4())
        started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        row = self.client.table("camera_sessions").insert({
            "session_id": session_id,
            "user_id": str(user_id),
            "started_at": started_at,
            "status": "running",
            "total_detection_events": 0,
        }).execute().data[0]
        return row

    def get_camera_session(self, session_id: str, user_id: str) -> dict | None:
        rows = (
            self.client.table("camera_sessions")
            .select("*")
            .eq("session_id", session_id)
            .eq("user_id", str(user_id))
            .limit(1)
            .execute()
            .data
        )
        return rows[0] if rows else None

    def finish_camera_session(self, session_id: str, user_id: str, status: str) -> None:
        if status not in {"completed", "interrupted", "error"}:
            raise ValueError("Unsupported final camera session status.")
        ended_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.client.table("camera_sessions").update({
            "status": status,
            "ended_at": ended_at,
        }).eq("session_id", session_id).eq("user_id", str(user_id)).execute()

    def record_detection_events(
        self,
        session_id: str,
        user_id: str,
        detections: list[dict],
        detected_at: str,
    ) -> None:
        if not detections:
            return
        existing = (
            self.client.table("camera_detection_records")
            .select("class_name,tracking_id")
            .eq("session_id", session_id)
            .eq("user_id", str(user_id))
            .execute()
            .data
        )
        seen_tracking_ids = {
            (normalize_class_name(row["class_name"]), str(row["tracking_id"]))
            for row in existing
            if row.get("tracking_id") is not None
        }
        timestamp = datetime.fromisoformat(detected_at)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        recent_records = (
            self.client.table("camera_detection_records")
            .select("id,class_name,x1,y1,x2,y2")
            .eq("session_id", session_id)
            .eq("user_id", str(user_id))
            .gte(
                "detected_at",
                (timestamp - timedelta(seconds=5)).isoformat(),
            )
            .lte("detected_at", timestamp.isoformat())
            .execute()
            .data
        )
        rows = _prepare_camera_detection_rows(
            session_id,
            str(user_id),
            detections,
            detected_at,
            seen_tracking_ids,
            recent_records,
        )
        self.client.table("camera_detection_records").insert(rows).execute()
        session = self.get_camera_session(session_id, user_id)
        if session:
            total = int(session.get("total_detection_events") or 0) + len(rows)
            self.client.table("camera_sessions").update({
                "total_detection_events": total,
            }).eq("session_id", session_id).eq("user_id", str(user_id)).execute()

    def save_camera_proof(
        self,
        session_id: str,
        user_id: str,
        bucket: str,
        path: str,
        captured_at: str,
        labels: dict,
    ) -> dict:
        row = self.client.table("camera_proof_files").insert({
            "session_id": session_id,
            "user_id": str(user_id),
            "storage_bucket": bucket,
            "storage_path": path,
            "captured_at": captured_at,
            "labels_json": labels,
        }).execute().data[0]
        return row

    def list_camera_sessions(self, user_id: str, limit: int = 20, offset: int = 0) -> tuple[list[dict], int]:
        all_rows = (
            self.client.table("camera_sessions")
            .select("*")
            .eq("user_id", str(user_id))
            .order("started_at", desc=True)
            .range(offset, offset + limit - 1)
            .execute()
            .data
        )
        count_row = (
            self.client.table("camera_sessions")
            .select("session_id", count="exact")
            .eq("user_id", str(user_id))
            .execute()
        )
        return all_rows, int(count_row.count or 0)

    def get_session_counts(self, session_id: str, user_id: str) -> list[dict]:
        records = (
            self.client.table("camera_detection_records")
            .select("class_name,tracking_id,unique_counted")
            .eq("session_id", session_id)
            .eq("user_id", str(user_id))
            .execute()
            .data
        )
        raw = Counter(row["class_name"] for row in records)
        unique = Counter(
            row["class_name"]
            for row in records
            if row.get("unique_counted")
        )
        tracked_ids = {
            (row["class_name"], str(row["tracking_id"]))
            for row in records
            if row.get("tracking_id")
        }
        tracked = Counter(class_name for class_name, _ in tracked_ids)
        return [
            {
                "class_name": name,
                "unique_count": unique[name],
                "tracked_count": tracked[name],
                "fallback_count": max(0, unique[name] - tracked[name]),
                "raw_event_count": raw[name],
            }
            for name in sorted(raw, key=lambda value: (-raw[value], value.lower()))
        ]

    def list_session_proofs(self, session_id: str, user_id: str) -> list[dict]:
        return (
            self.client.table("camera_proof_files")
            .select("*")
            .eq("session_id", session_id)
            .eq("user_id", str(user_id))
            .order("captured_at", desc=False)
            .execute()
            .data
        )

    def get_proof(self, proof_id: int, user_id: str) -> dict | None:
        rows = (
            self.client.table("camera_proof_files")
            .select("*")
            .eq("id", proof_id)
            .eq("user_id", str(user_id))
            .limit(1)
            .execute()
            .data
        )
        return rows[0] if rows else None

    def delete_camera_session(self, session_id: str, user_id: str) -> bool:
        if not self.get_camera_session(session_id, user_id):
            return False
        proofs = self.list_session_proofs(session_id, user_id)
        self.client.table("camera_sessions").delete().eq(
            "session_id", session_id
        ).eq("user_id", str(user_id)).execute()
        return True

    def get_image_summary(self, user_id: str) -> dict:
        uploads = (
            self.client.table("image_uploads")
            .select("id,original_name,created_at")
            .eq("user_id", str(user_id))
            .order("created_at", desc=True)
            .execute()
            .data
        )
        counts = (
            self.client.table("image_detection_counts")
            .select("image_upload_id,class_name,object_count,detected_at")
            .eq("user_id", str(user_id))
            .execute()
            .data
        )
        total_objects = sum(int(row["object_count"]) for row in counts)
        class_totals = Counter()
        for row in counts:
            class_totals[row["class_name"]] += int(row["object_count"])
        top = class_totals.most_common(1)
        recent_ids = {row["id"] for row in uploads[:5]}
        history = []
        for upload in uploads[:5]:
            upload_counts = [
                row for row in counts
                if row.get("image_upload_id") == upload["id"]
            ]
            history.append({
                "image_name": upload["original_name"],
                "total_objects": sum(int(row["object_count"]) for row in upload_counts),
                "detected_at": upload["created_at"],
            })
        return {
            "total_images": len(uploads),
            "total_objects": total_objects,
            "top_object": top[0][0] if top else "N/A",
            "chart_labels": list(class_totals.keys()),
            "chart_values": list(class_totals.values()),
            "daily_labels": [],
            "daily_values": [],
            "history": history,
            "has_data": bool(uploads or counts),
        }

    def delete_report(self, report_id: str, user_id: str) -> dict | None:
        rows = (
            self.client.table("reports")
            .select("*")
            .eq("id", report_id)
            .eq("user_id", str(user_id))
            .limit(1)
            .execute()
            .data
        )
        if not rows:
            return None
        report = rows[0]
        self.client.table("reports").delete().eq("id", report_id).eq(
            "user_id", str(user_id)
        ).execute()
        return report

    def delete_image_upload(self, upload_id: str, user_id: str) -> dict | None:
        rows = (
            self.client.table("image_uploads")
            .select("*")
            .eq("id", upload_id)
            .eq("user_id", str(user_id))
            .limit(1)
            .execute()
            .data
        )
        if not rows:
            return None
        upload = rows[0]
        self.client.table("image_uploads").delete().eq("id", upload_id).eq(
            "user_id", str(user_id)
        ).execute()
        return upload


def insert_image_detection(user_id: str, original_name: str, upload: dict, processed: dict,
                           detections: list[dict], detection_source: str,
                           detection_message: str | None) -> str | None:
    config = load_database_config()
    if not config.postgres_enabled:
        return None
    try:
        import psycopg
        with psycopg.connect(config.database_url) as conn:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO public.profiles (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING",
                    (user_id,),
                )
                upload_id = conn.execute(
                    """
                    INSERT INTO public.image_uploads
                        (user_id, original_name, storage_bucket, storage_path,
                         processed_bucket, processed_path, mime_type, size_bytes,
                         detection_source, detection_message)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    RETURNING id
                    """,
                    (user_id, original_name, upload["bucket"], upload["path"],
                     processed["bucket"], processed["path"], upload["content_type"],
                     upload["size_bytes"], detection_source, detection_message),
                ).fetchone()[0]
                for detection in detections:
                    conn.execute(
                        """
                        INSERT INTO public.detection_results
                            (image_upload_id, user_id, class_name, class_id, confidence,
                             x1, y1, x2, y2)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        """,
                        (upload_id, user_id, detection["class_name"],
                         detection.get("class_id"), detection.get("confidence"),
                         *detection["bbox"][:4]),
                    )
                from collections import Counter
                for class_name, count in Counter(d["class_name"] for d in detections).items():
                    conn.execute(
                        """
                        INSERT INTO public.image_detection_counts
                            (image_upload_id, user_id, class_name, object_count)
                        VALUES (%s,%s,%s,%s)
                        """,
                        (upload_id, user_id, class_name, count),
                    )
        return str(upload_id)
    except (ImportError, Exception) as direct_error:
        # Supabase REST is used as a transaction-independent fallback on hosts
        # that cannot load libpq. The SQL schema must already be installed.
        try:
            from supabase import create_client
            key = config.supabase_service_role_key
            if not key:
                raise direct_error
            client = create_client(config.supabase_url, key)
            client.table("profiles").upsert(
                {"user_id": user_id},
                on_conflict="user_id",
            ).execute()
            upload_row = client.table("image_uploads").insert({
                "user_id": user_id,
                "original_name": original_name,
                "storage_bucket": upload["bucket"],
                "storage_path": upload["path"],
                "processed_bucket": processed["bucket"],
                "processed_path": processed["path"],
                "mime_type": upload["content_type"],
                "size_bytes": upload["size_bytes"],
                "detection_source": detection_source,
                "detection_message": detection_message,
            }).execute().data[0]
            upload_id = upload_row["id"]
            if detections:
                client.table("detection_results").insert([
                    {
                        "image_upload_id": upload_id,
                        "user_id": user_id,
                        "class_name": detection["class_name"],
                        "class_id": detection.get("class_id"),
                        "confidence": detection.get("confidence"),
                        "x1": detection["bbox"][0],
                        "y1": detection["bbox"][1],
                        "x2": detection["bbox"][2],
                        "y2": detection["bbox"][3],
                    }
                    for detection in detections
                ]).execute()
            from collections import Counter
            counts = Counter(d["class_name"] for d in detections)
            if counts:
                client.table("image_detection_counts").insert([
                    {
                        "image_upload_id": upload_id,
                        "user_id": user_id,
                        "class_name": class_name,
                        "object_count": count,
                    }
                    for class_name, count in counts.items()
                ]).execute()
            return str(upload_id)
        except Exception as rest_error:
            raise RuntimeError("Supabase database write failed") from rest_error


def insert_report(user_id: str, report_type: str, metadata: dict,
                  image_upload_id: str | None = None,
                  camera_session_id: str | None = None) -> str | None:
    config = load_database_config()
    if not config.postgres_enabled:
        return None
    try:
        import psycopg
        with psycopg.connect(config.database_url) as conn:
            with conn.transaction():
                conn.execute(
                    "INSERT INTO public.profiles (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING",
                    (user_id,),
                )
                row = conn.execute(
                    """
                    INSERT INTO public.reports
                        (user_id, image_upload_id, camera_session_id, report_type,
                         storage_bucket, storage_path)
                    VALUES (%s,%s,%s,%s,%s,%s)
                    RETURNING id
                    """,
                    (user_id, image_upload_id, camera_session_id, report_type,
                     metadata["bucket"], metadata["path"]),
                ).fetchone()
        return str(row[0])
    except Exception:
        try:
            from supabase import create_client
            client = create_client(config.supabase_url, config.supabase_service_role_key)
            client.table("profiles").upsert(
                {"user_id": user_id},
                on_conflict="user_id",
            ).execute()
            row = client.table("reports").insert({
                "user_id": user_id,
                "image_upload_id": image_upload_id,
                "camera_session_id": camera_session_id,
                "report_type": report_type,
                "storage_bucket": metadata["bucket"],
                "storage_path": metadata["path"],
            }).execute().data[0]
            return str(row["id"])
        except Exception as rest_error:
            raise RuntimeError("Supabase report write failed") from rest_error
