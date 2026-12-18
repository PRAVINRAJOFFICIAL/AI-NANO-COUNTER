"""Best-effort SQLite-to-Supabase metadata export.

Source SQLite data is never deleted or modified.
"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import psycopg


ROOT = Path(__file__).resolve().parents[2]
SOURCE_DB = ROOT / "database" / "app.db"
ANALYTICS_DB = ROOT / "analytics.db"


def main() -> None:
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required.")

    with psycopg.connect(database_url) as conn:
        with conn.transaction():
            if SOURCE_DB.is_file():
                source = sqlite3.connect(SOURCE_DB)
                source.row_factory = sqlite3.Row
                try:
                    for row in source.execute(
                        "SELECT DISTINCT user_id FROM camera_sessions"
                    ):
                        conn.execute(
                            "INSERT INTO public.profiles(user_id) VALUES (%s) "
                            "ON CONFLICT(user_id) DO NOTHING",
                            (row["user_id"],),
                        )
                    for row in source.execute(
                        "SELECT session_id, public_report_id, user_id, "
                        "started_at, ended_at, status, total_detection_events "
                        "FROM camera_sessions"
                    ):
                        conn.execute(
                            """
                            INSERT INTO public.camera_sessions
                                (session_id, public_report_id, user_id, started_at,
                                 ended_at, status, total_detection_events)
                            VALUES (NULLIF(%s,'')::uuid,%s,%s,%s,%s,%s,%s)
                            ON CONFLICT(session_id) DO NOTHING
                            """,
                            (
                                row["session_id"],
                                row["public_report_id"],
                                row["user_id"],
                                row["started_at"],
                                row["ended_at"],
                                row["status"],
                                row["total_detection_events"],
                            ),
                        )
                finally:
                    source.close()

            if ANALYTICS_DB.is_file():
                analytics = sqlite3.connect(ANALYTICS_DB)
                analytics.row_factory = sqlite3.Row
                try:
                    for row in analytics.execute(
                        "SELECT DISTINCT user_id FROM detections"
                    ):
                        conn.execute(
                            "INSERT INTO public.profiles(user_id) VALUES (%s) "
                            "ON CONFLICT(user_id) DO NOTHING",
                            (str(row["user_id"]),),
                        )
                finally:
                    analytics.close()
    print("SQLite source data was preserved and available metadata was exported.")


if __name__ == "__main__":
    main()
