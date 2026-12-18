import os
import uuid

import pytest
from dotenv import load_dotenv
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path

from config.database import SupabaseDatabase, insert_image_detection, insert_report


load_dotenv()


pytestmark = pytest.mark.skipif(
    not os.getenv("SUPABASE_URL")
    or not os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    or not os.getenv("DATABASE_URL"),
    reason="Live Supabase credentials are not configured",
)


def test_live_supabase_image_detection_crud_cleanup():
    db = SupabaseDatabase()
    user_id = "integration-image-" + uuid.uuid4().hex
    upload_id = insert_image_detection(
        user_id,
        "integration-test.jpg",
        {
            "bucket": "nano-counter-images",
            "path": f"{user_id}/integration-test.jpg",
            "content_type": "image/jpeg",
            "size_bytes": 1,
        },
        {
            "bucket": "nano-counter-images",
            "path": f"{user_id}/integration-test-processed.jpg",
            "content_type": "image/jpeg",
            "size_bytes": 1,
        },
        [{
            "class_name": "person",
            "class_id": 0,
            "confidence": 0.95,
            "bbox": [1, 2, 30, 40],
        }],
        "yolo11l",
        None,
    )

    assert upload_id
    summary = db.get_image_summary(user_id)
    assert summary["total_images"] == 1
    assert summary["total_objects"] == 1
    assert summary["top_object"] == "person"

    deleted = db.delete_image_upload(upload_id, user_id)
    assert deleted is not None


def test_live_supabase_camera_session_detection_report_cleanup():
    db = SupabaseDatabase()
    user_id = "integration-camera-" + uuid.uuid4().hex
    camera = db.create_camera_session(user_id)
    session_id = camera["session_id"]

    db.record_detection_events(
        session_id,
        user_id,
        [{
            "class_name": "person",
            "class_id": 0,
            "confidence": 0.91,
            "bbox": [1, 2, 30, 40],
            "tracking_id": "track-1",
            "unique_counted": True,
        }],
        "2026-12-11T04:00:00.000Z",
    )
    counts = db.get_session_counts(session_id, user_id)
    assert counts[0]["class_name"] == "person"
    assert counts[0]["unique_count"] == 1
    assert counts[0]["raw_event_count"] == 1

    proof = db.save_camera_proof(
        session_id,
        user_id,
        "nano-counter-camera",
        f"{user_id}/{session_id}/integration.jpg",
        "2026-12-11T04:00:00.000Z",
        {"person": 1},
    )
    assert proof["id"] is not None
    assert db.get_proof(proof["id"], user_id) is not None

    db.finish_camera_session(session_id, user_id, "completed")
    assert db.get_camera_session(session_id, user_id)["status"] == "completed"
    assert db.delete_camera_session(session_id, user_id)


def test_live_supabase_report_crud_cleanup():
    db = SupabaseDatabase()
    user_id = "integration-report-" + uuid.uuid4().hex
    report_id = insert_report(
        user_id,
        "camera",
        {
            "bucket": "nano-counter-reports",
            "path": f"{user_id}/integration-report.pdf",
        },
    )
    assert report_id
    deleted = db.delete_report(report_id, user_id)
    assert deleted is not None


def test_live_supabase_cross_user_isolation():
    db = SupabaseDatabase()
    owner = "isolation-owner-" + uuid.uuid4().hex
    other = "isolation-other-" + uuid.uuid4().hex

    db.ensure_profile(owner)
    db.ensure_profile(other)
    owner_camera = db.create_camera_session(owner)
    owner_session_id = owner_camera["session_id"]

    assert db.get_camera_session(owner_session_id, owner) is not None
    assert db.get_camera_session(owner_session_id, other) is None
    assert db.delete_camera_session(owner_session_id, other) is False
    assert db.delete_camera_session(owner_session_id, owner) is True


def test_flask_routes_preserve_local_fallback_for_dedicated_identity(monkeypatch):
    import app as flask_app

    monkeypatch.setenv("STORAGE_MODE", "local")
    with flask_app.app.test_client() as client:
        with client.session_transaction() as browser_session:
            browser_session["user"] = {
                "user_id": "audit-dedicated-user",
                "uid": "audit-dedicated-user",
                "firebase_authenticated": True,
            }
        dashboard = client.get("/dashboard")
        image_page = client.get("/image")
        reports_page = client.get("/reports")
        profile_page = client.get("/profile")

    assert dashboard.status_code == 200
    assert image_page.status_code == 200
    assert reports_page.status_code == 200
    assert profile_page.status_code == 200


def test_flask_cloud_mode_smoke_with_isolated_user(monkeypatch):
    import app as flask_app
    from config.database import SupabaseDatabase

    uid = "cloud-smoke-" + uuid.uuid4().hex
    monkeypatch.setenv("STORAGE_MODE", "supabase")
    db = SupabaseDatabase()

    with flask_app.app.test_client() as client:
        with client.session_transaction() as browser_session:
            browser_session["user"] = {
                "user_id": uid,
                "uid": uid,
                "firebase_authenticated": True,
            }

        dashboard = client.get("/dashboard")
        reports = client.get("/reports")
        camera_start = client.post("/camera/start")

        assert dashboard.status_code == 200
        assert reports.status_code == 200
        assert camera_start.status_code in {200, 409}

        if camera_start.status_code == 200:
            data = camera_start.get_json()
            session_id = data["session_id"]
            stop = client.post(
                "/stop_camera",
                json={"session_id": session_id},
            )
            assert stop.status_code in {200, 503}
            if stop.status_code == 200:
                assert db.delete_camera_session(session_id, uid)


def _firebase_id_tokens_for_live_rls():
    import firebase_admin
    import firebase_auth
    from firebase_admin import auth as firebase_auth_admin

    js = Path("static/js/firebase.js").read_text(encoding="utf-8")
    match = re.search(r'apiKey:\s*"([^"]+)"', js)
    if not match:
        pytest.skip("Firebase browser API key is unavailable.")
    api_key = match.group(1)
    users = []
    tokens = {}
    for label in ("owner-a", "owner-b"):
        try:
            uid = f"rls-{label}-" + uuid.uuid4().hex
            firebase_auth_admin.create_user(
                uid=uid,
                email=f"{uid}@example.invalid",
                display_name=label,
            )
            firebase_auth_admin.set_custom_user_claims(
                uid,
                {"role": "authenticated"},
            )
            users.append(uid)
            custom_token = firebase_auth_admin.create_custom_token(uid)
            if isinstance(custom_token, bytes):
                custom_token = custom_token.decode("utf-8")
            endpoint = (
                "https://identitytoolkit.googleapis.com/v1/"
                "accounts:signInWithCustomToken"
                f"?key={urllib.parse.quote(api_key, safe='')}"
            )
            request = urllib.request.Request(
                endpoint,
                data=json.dumps({"token": custom_token, "returnSecureToken": True}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=15) as response:
                payload = json.loads(response.read().decode("utf-8"))
            tokens[uid] = payload["idToken"]
        except Exception as error:
            for uid in users:
                try:
                    firebase_auth_admin.delete_user(uid)
                except Exception:
                    pass
            pytest.skip(f"Firebase live ID-token exchange unavailable: {type(error).__name__}")
    return users, tokens


def test_live_firebase_jwt_supabase_rls_separate_users():
    users, tokens = _firebase_id_tokens_for_live_rls()
    url = os.getenv("SUPABASE_URL")
    anon_key = os.getenv("SUPABASE_ANON_KEY")
    service_key = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    if not url or not anon_key or not service_key:
        pytest.skip("Supabase keys are unavailable.")

    import firebase_admin
    from firebase_admin import auth as firebase_auth_admin
    from supabase import create_client

    service = create_client(url, service_key)
    owner_a, owner_b = users
    try:
        service.table("profiles").upsert(
            [
                {"user_id": owner_a, "firebase_uid": owner_a},
                {"user_id": owner_b, "firebase_uid": owner_b},
            ],
            on_conflict="user_id",
        ).execute()

        client_a = create_client(url, anon_key)
        client_a.postgrest.auth(tokens[owner_a])
        try:
            own = client_a.table("profiles").select("*").eq("user_id", owner_a).execute()
            cross = client_a.table("profiles").select("*").eq("user_id", owner_b).execute()
        except Exception as error:
            code = getattr(error, "code", None)
            if code == "PGRST301":
                pytest.fail(
                    "Supabase rejected Firebase JWT: third-party Firebase provider "
                    "is not configured or has no suitable JWT key."
                )
            pytest.fail(f"Supabase Firebase JWT SELECT failed: {type(error).__name__}")
        assert len(own.data) == 1
        assert len(cross.data) == 0

        own_profile_update = client_a.table("profiles").update({
            "display_name": "own-update",
        }).eq("user_id", owner_a).execute()
        assert len(own_profile_update.data) == 1

        try:
            client_a.table("profiles").update({
                "display_name": "cross-update",
            }).eq("user_id", owner_b).execute()
        except Exception as error:
            code = getattr(error, "code", None)
            assert code in {None, "42501", "PGRST116"}
        cross_update = service.table("profiles").select("display_name").eq(
            "user_id", owner_b
        ).execute().data
        assert not cross_update or cross_update[0].get("display_name") != "cross-update"

        cross_insert_id = "cross-insert-" + uuid.uuid4().hex
        try:
            client_a.table("profiles").insert({
                "user_id": cross_insert_id,
                "firebase_uid": cross_insert_id,
            }).execute()
            pytest.fail("RLS cross-user profile INSERT was not denied.")
        except Exception:
            pass
        assert (
            len(service.table("profiles").select("*").eq(
                "user_id", cross_insert_id
            ).execute().data)
            == 0
        )

        try:
            deleted_profile = client_a.table("profiles").delete().eq(
                "user_id", owner_b
            ).execute().data
            assert deleted_profile == []
        except Exception as error:
            code = getattr(error, "code", None)
            assert code in {None, "42501", "PGRST116"}
        assert (
            len(service.table("profiles").select("*").eq(
                "user_id", owner_b
            ).execute().data)
            == 1
        )

        owner_b_upload = service.table("image_uploads").insert({
            "user_id": owner_b,
            "original_name": "cross-owner-report.jpg",
            "storage_bucket": "nano-counter-images",
            "storage_path": f"{owner_b}/cross-owner-report.jpg",
            "mime_type": "image/jpeg",
            "size_bytes": 1,
        }).execute().data[0]
        owner_b_report = service.table("reports").insert({
            "user_id": owner_b,
            "image_upload_id": owner_b_upload["id"],
            "report_type": "image",
            "storage_bucket": "nano-counter-reports",
            "storage_path": f"{owner_b}/cross-owner-report.pdf",
        }).execute().data[0]
        cross_report_select = client_a.table("reports").select("*").eq(
            "id", owner_b_report["id"]
        ).execute().data
        assert cross_report_select == []
        deleted_cross_report = client_a.table("reports").delete().eq(
            "id", owner_b_report["id"]
        ).execute().data
        assert deleted_cross_report == []
        assert (
            len(service.table("reports").select("*").eq(
                "id", owner_b_report["id"]
            ).execute().data)
            == 1
        )

        own_session = client_a.table("camera_sessions").insert({
            "session_id": str(uuid.uuid4()),
            "public_report_id": None,
            "user_id": owner_a,
            "started_at": "2026-12-11T05:00:00Z",
            "status": "running",
        }).execute().data[0]

        try:
            client_a.table("camera_sessions").insert({
                "session_id": str(uuid.uuid4()),
                "public_report_id": None,
                "user_id": owner_b,
                "started_at": "2026-12-11T05:00:00Z",
                "status": "running",
            }).execute()
            pytest.fail("RLS cross-user camera INSERT was not denied.")
        except Exception:
            pass

        try:
            client_a.table("camera_sessions").delete().eq(
                "session_id", own_session["session_id"]
            ).execute()
        except Exception as error:
            pytest.fail(f"Own camera DELETE was denied: {type(error).__name__}")

        cross_session = service.table("camera_sessions").insert({
            "session_id": str(uuid.uuid4()),
            "public_report_id": None,
            "user_id": owner_b,
            "started_at": "2026-12-11T05:00:00Z",
            "status": "running",
        }).execute().data[0]
        try:
            deleted_cross = client_a.table("camera_sessions").delete().eq(
                "session_id", cross_session["session_id"]
            ).execute().data
            assert deleted_cross == []
        except Exception as error:
            code = getattr(error, "code", None)
            if code == "PGRST301":
                pytest.fail("Supabase Firebase JWT bridge rejected the request.")
            pytest.fail(f"Cross-user DELETE verification failed: {type(error).__name__}")
        finally:
            service.table("camera_sessions").delete().eq(
                "session_id", cross_session["session_id"]
            ).execute()
    except Exception as error:
        code = getattr(error, "code", None)
        if code == "PGRST301":
            pytest.fail(
                "Supabase rejected the Firebase JWT because the Firebase "
                "Third-Party Auth provider or JWT key is not configured."
            )
        pytest.fail(f"Live Firebase-to-Supabase RLS bridge failed: {type(error).__name__}")
    finally:
        try:
            if "owner_b_upload" in locals():
                service.table("reports").delete().eq(
                    "image_upload_id", owner_b_upload["id"]
                ).execute()
                service.table("image_uploads").delete().eq(
                    "id", owner_b_upload["id"]
                ).execute()
        except Exception:
            pass
        service.table("profiles").delete().eq("user_id", owner_a).execute()
        service.table("profiles").delete().eq("user_id", owner_b).execute()
        for uid in users:
            try:
                firebase_auth_admin.delete_user(uid)
            except Exception:
                pass

