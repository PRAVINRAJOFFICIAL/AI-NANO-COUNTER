import os

import firebase_admin
from firebase_admin import auth, credentials
from dotenv import load_dotenv

load_dotenv()

try:
    firebase_admin.get_app()
except ValueError:
    credential_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if not credential_path:
        raise RuntimeError(
            "GOOGLE_APPLICATION_CREDENTIALS must point to the new Firebase "
            "service-account JSON file."
        )
    credential_path = os.path.abspath(os.path.expandvars(credential_path))
    if not os.path.isfile(credential_path):
        raise RuntimeError(
            "GOOGLE_APPLICATION_CREDENTIALS does not point to an existing file."
        )
    firebase_admin.initialize_app(credentials.Certificate(credential_path))


def verify_token(id_token):
    if not isinstance(id_token, str) or not id_token.strip():
        raise ValueError("A Firebase ID token is required.")
    if id_token.count(".") != 2:
        raise ValueError("Malformed Firebase ID token.")
    decoded = auth.verify_id_token(id_token.strip(), check_revoked=True)
    uid = decoded.get("uid") or decoded.get("sub")
    if not isinstance(uid, str) or not uid.strip():
        raise ValueError("The Firebase token did not contain a subject.")
    app = firebase_admin.get_app()
    project_id = getattr(app, "project_id", None) or os.getenv("FIREBASE_PROJECT_ID")
    if project_id:
        if decoded.get("aud") != project_id:
            raise ValueError("The Firebase token audience is invalid.")
        if decoded.get("iss") != f"https://securetoken.google.com/{project_id}":
            raise ValueError("The Firebase token issuer is invalid.")
    if decoded.get("sub") not in {None, uid}:
        raise ValueError("The Firebase token subject is inconsistent.")
    decoded["uid"] = uid
    return decoded


def ensure_authenticated_role(uid: str) -> bool:
    if not isinstance(uid, str) or not uid.strip():
        raise ValueError("A Firebase UID is required.")
    user = auth.get_user(uid)
    claims = dict(user.custom_claims or {})
    if claims.get("role") == "authenticated":
        return False
    claims["role"] = "authenticated"
    auth.set_custom_user_claims(uid, claims)
    return True