from pathlib import Path

import firebase_admin
import pytest


def test_firebase_admin_initializes_from_application_credentials():
    import firebase_auth

    app = firebase_admin.get_app()
    assert app is not None


def test_repository_does_not_track_firebase_json_or_env(tmp_path):
    import subprocess

    tracked = subprocess.check_output(["git", "ls-files"], text=True)
    assert "firebase-adminsdk-" not in tracked
    assert "\n.env\n" not in f"\n{tracked}\n"


def test_verify_token_rejects_missing_or_malformed_token(monkeypatch):
    import firebase_auth

    for token in ("", "not-a-jwt"):
        with pytest.raises(ValueError):
            firebase_auth.verify_token(token)


def test_verify_token_accepts_valid_decoded_identity(monkeypatch):
    import firebase_auth

    def fake_verify(token, check_revoked=False):
        assert check_revoked is True
        return {
            "uid": "firebase-test-user",
            "sub": "firebase-test-user",
            "email": "test@example.invalid",
            "exp": 2000000000,
            "aud": "ai-nano-counter-87b7c",
            "iss": "https://securetoken.google.com/ai-nano-counter-87b7c",
        }

    monkeypatch.setattr(firebase_auth.auth, "verify_id_token", fake_verify)
    decoded = firebase_auth.verify_token("a.b.c")
    assert decoded["uid"] == "firebase-test-user"


def test_verify_token_rejects_revoked_or_invalid_token(monkeypatch):
    import firebase_auth

    def fake_verify(_token, check_revoked=False):
        raise RuntimeError("revoked")

    monkeypatch.setattr(firebase_auth.auth, "verify_id_token", fake_verify)
    with pytest.raises(RuntimeError, match="revoked"):
        firebase_auth.verify_token("a.b.c")


def test_verify_token_rejects_expired_token(monkeypatch):
    import firebase_auth

    def fake_verify(_token, check_revoked=False):
        raise RuntimeError("expired")

    monkeypatch.setattr(firebase_auth.auth, "verify_id_token", fake_verify)
    with pytest.raises(RuntimeError, match="expired"):
        firebase_auth.verify_token("a.b.c")


def test_verify_token_route_uses_uid_not_client_identity(monkeypatch):
    import app as flask_app

    monkeypatch.setattr(
        flask_app,
        "verify_token",
        lambda _token: {
            "uid": "trusted-firebase-uid",
            "sub": "trusted-firebase-uid",
            "exp": 2000000000,
            "email": "test@example.invalid",
        },
    )
    monkeypatch.setattr(flask_app, "ensure_authenticated_role", lambda _uid: False)
    with flask_app.app.test_client() as client:
        response = client.post(
            "/verify_token",
            json={"idToken": "a.b.c", "userId": "attacker-controlled-id"},
        )
        assert response.status_code == 200
        assert response.get_json()["success"] is True
        with client.session_transaction() as browser_session:
            user = browser_session["user"]
            assert user["uid"] == "trusted-firebase-uid"
            assert user["user_id"] == "trusted-firebase-uid"


def test_verify_token_route_rejects_missing_and_invalid_tokens(monkeypatch):
    import app as flask_app

    with flask_app.app.test_client() as client:
        missing = client.post("/verify_token", json={})
        assert missing.status_code == 400

        monkeypatch.setattr(
            flask_app,
            "verify_token",
            lambda _token: (_ for _ in ()).throw(RuntimeError("invalid token")),
        )
        invalid = client.post("/verify_token", json={"idToken": "tampered.token"})
        assert invalid.status_code == 401


def test_supabase_config_endpoint_never_returns_service_role_key():
    import app as flask_app

    with flask_app.app.test_client() as client:
        with client.session_transaction() as browser_session:
            browser_session["user"] = {
                "uid": "config-test-user",
                "user_id": "config-test-user",
                "firebase_authenticated": True,
            }
        response = client.get("/api/supabase-config")
        assert response.status_code == 200
        payload = response.get_json()
        assert "anonKey" in payload
        assert "service_role" not in response.get_data(as_text=True).lower()


def test_login_required_rejects_missing_or_expired_session():
    import app as flask_app

    with flask_app.app.test_client() as client:
        missing = client.get("/dashboard")
        assert missing.status_code in {302, 401}

        with client.session_transaction() as browser_session:
            browser_session["user"] = {
                "uid": "expired-test-user",
                "user_id": "expired-test-user",
                "firebase_authenticated": True,
                "auth_expires_at": 1,
            }
        expired = client.get("/dashboard")
        assert expired.status_code in {302, 401}


def test_mutating_routes_reject_cross_origin_requests():
    import app as flask_app

    with flask_app.app.test_client() as client:
        with client.session_transaction() as browser_session:
            browser_session["user"] = {
                "uid": "origin-test-user",
                "user_id": "origin-test-user",
                "firebase_authenticated": True,
            }
        response = client.post(
            "/camera/start",
            headers={"Origin": "https://evil.example"},
        )
        assert response.status_code == 403


def test_logout_uses_post_and_clears_the_flask_session():
    import app as flask_app

    with flask_app.app.test_client() as client:
        with client.session_transaction() as browser_session:
            browser_session["user"] = {
                "uid": "logout-test-user",
                "user_id": "logout-test-user",
                "firebase_authenticated": True,
            }

        assert client.get("/logout").status_code == 405
        response = client.post("/logout")

        assert response.status_code == 302
        with client.session_transaction() as browser_session:
            assert "user" not in browser_session
