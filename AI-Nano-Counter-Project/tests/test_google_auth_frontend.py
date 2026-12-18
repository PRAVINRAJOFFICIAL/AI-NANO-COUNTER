from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_google_login_uses_module_listener_and_project_auth_domain():
    login_html = (ROOT / "templates" / "login.html").read_text(encoding="utf-8")
    firebase_js = (ROOT / "static" / "js" / "firebase.js").read_text(encoding="utf-8")

    assert 'onclick="googleLogin()"' not in login_html
    assert 'id="google-login-btn"' in login_html
    assert 'addEventListener("click", googleLogin)' in firebase_js
    assert 'authDomain: "ai-nano-counter-87b7c.firebaseapp.com"' in firebase_js
    assert "4ff3fm8-5000.incl1.devtunnels.ms" not in firebase_js
    assert "authDomain" in firebase_js


def test_google_auth_has_required_error_handling_and_single_init():
    firebase_js = (ROOT / "static" / "js" / "firebase.js").read_text(encoding="utf-8")

    for code in (
        "auth/popup-blocked",
        "auth/popup-closed-by-user",
        "auth/cancelled-popup-request",
        "auth/account-exists-with-different-credential",
        "auth/unauthorized-domain",
        "auth/network-request-failed",
    ):
        assert code in firebase_js

    assert "initializeApp(firebaseConfig)" in firebase_js
    assert firebase_js.count("initializeApp(firebaseConfig)") == 1
    assert "signInWithPopup(auth, provider)" in firebase_js
    assert "signOut(auth)" in firebase_js


def test_firebase_supabase_identity_bridge_uses_anon_key_and_id_token():
    firebase_js = (ROOT / "static" / "js" / "firebase.js").read_text(encoding="utf-8")

    assert "initializeSupabaseIdentityBridge" in firebase_js
    assert "accessToken: async () => firebaseIdToken" in firebase_js
    assert "SUPABASE_SERVICE_ROLE_KEY" not in firebase_js
    assert "service_role" not in firebase_js


def test_logout_submits_a_post_request():
    firebase_js = (ROOT / "static" / "js" / "firebase.js").read_text(encoding="utf-8")

    assert 'logoutForm.method = "post"' in firebase_js
    assert 'logoutForm.action = "/logout"' in firebase_js
