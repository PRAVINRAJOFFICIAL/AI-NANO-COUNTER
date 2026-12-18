import os
import sqlite3
import threading

from models.database import get_or_create_profile_id, init_db


def test_profile_id_is_persistent_and_unique(tmp_path, monkeypatch):
    db_path = tmp_path / "app.db"
    monkeypatch.chdir(tmp_path)
    init_db(db_path=str(db_path))

    first = get_or_create_profile_id("uid-123", db_path=str(db_path))
    second = get_or_create_profile_id("uid-123", db_path=str(db_path))
    third = get_or_create_profile_id("uid-456", db_path=str(db_path))

    assert first == "PR-001"
    assert second == "PR-001"
    assert third == "PR-002"

    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT firebase_uid, profile_id FROM profile_ids ORDER BY id"
    ).fetchall()
    conn.close()

    assert rows == [("uid-123", "PR-001"), ("uid-456", "PR-002")]


def test_profile_ids_remain_unique_under_concurrent_creation(tmp_path, monkeypatch):
    db_path = tmp_path / "concurrent-app.db"
    monkeypatch.chdir(tmp_path)
    init_db(db_path=str(db_path))

    barrier = threading.Barrier(6)
    results = []
    errors = []

    def worker(uid):
        try:
            barrier.wait()
            results.append(get_or_create_profile_id(uid, db_path=str(db_path)))
        except Exception as exc:  # pragma: no cover - pytest displays the failure
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(f"uid-{index}",)) for index in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert len(results) == 6
    assert len(set(results)) == 6
    assert [result for result in results if result == "PR-001"]
