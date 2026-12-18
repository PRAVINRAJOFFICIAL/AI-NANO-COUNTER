from __future__ import annotations

from services.storage_service import StorageService


class ReportService:
    def __init__(self, storage: StorageService):
        self.storage = storage

    def purge_expired_reports(self, database_url: str) -> int:
        try:
            import psycopg
        except ImportError as error:
            raise RuntimeError("psycopg is required for report cleanup.") from error
        with psycopg.connect(database_url) as conn:
            expired = conn.execute(
                """
                SELECT id, storage_bucket, storage_path
                FROM public.reports
                WHERE expires_at <= now()
                """
            ).fetchall()
            removed = 0
            for report_id, bucket, path in expired:
                with conn.transaction():
                    self.storage.delete(bucket, [path])
                    conn.execute("DELETE FROM public.reports WHERE id = %s", (report_id,))
                removed += 1
            conn.commit()
        return removed
