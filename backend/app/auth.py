"""
Firebase Authentication middleware & FastAPI dependency (`auth.py`).

Supports silent Firebase Anonymous Auth + optional Email/Password account linking:
- Verifies Firebase ID tokens via `firebase_admin.auth.verify_id_token` (supports
  `Authorization: Bearer <token>` and `?token=<token>` for SSE `EventSource`).
- When `FIREBASE_AUTH_REQUIRED=true`, missing or invalid tokens return HTTP 401.
- When `FIREBASE_AUTH_REQUIRED=false` (default for local dev & pytest), falls back
  to `X-Session-ID` header if supplied, otherwise `"default"`.
"""
from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException, Request

log = logging.getLogger(__name__)

_SAFE_UID_RE = re.compile(r"[^A-Za-z0-9_-]+")
_FIREBASE_INIT_LOCK = threading.Lock()
_FIREBASE_APP = None


@dataclass(frozen=True)
class AuthenticatedUser:
    uid: str
    is_anonymous: bool = True
    email: Optional[str] = None
    auth_mode: str = "default"  # "firebase_anonymous" | "firebase_email" | "session_header" | "default"


def sanitize_uid(raw: str) -> str:
    cleaned = _SAFE_UID_RE.sub("_", (raw or "").strip())[:128]
    return cleaned or "default"


def is_firebase_auth_required() -> bool:
    return (os.getenv("FIREBASE_AUTH_REQUIRED") or "").strip().lower() in ("1", "true", "yes", "on")


def _get_firebase_project_id() -> str:
    return (
        os.getenv("FIREBASE_PROJECT_ID")
        or os.getenv("GOOGLE_CLOUD_PROJECT")
        or ""
    ).strip()


def _ensure_firebase_app():
    global _FIREBASE_APP
    if _FIREBASE_APP is not None:
        return _FIREBASE_APP
    with _FIREBASE_INIT_LOCK:
        if _FIREBASE_APP is not None:
            return _FIREBASE_APP
        import firebase_admin

        if firebase_admin._apps:
            _FIREBASE_APP = firebase_admin.get_app()
            return _FIREBASE_APP
        project_id = _get_firebase_project_id()
        options = {"projectId": project_id} if project_id else None
        _FIREBASE_APP = firebase_admin.initialize_app(options=options)
        return _FIREBASE_APP


def verify_firebase_id_token(id_token: str) -> AuthenticatedUser:
    """Cryptographically verify a Firebase ID token (Anonymous or Email/Password)."""
    try:
        from firebase_admin import auth as fb_auth

        app = _ensure_firebase_app()
        decoded = fb_auth.verify_id_token(id_token, app=app)
    except Exception as exc:
        log.warning("Firebase ID token verification failed: %s", exc)
        raise HTTPException(status_code=401, detail="Invalid or expired Firebase authentication token.") from exc

    uid = sanitize_uid(str(decoded.get("uid") or decoded.get("sub") or ""))
    if not uid or uid == "default":
        raise HTTPException(status_code=401, detail="Firebase token missing valid uid.")

    firebase_claim = decoded.get("firebase") if isinstance(decoded.get("firebase"), dict) else {}
    provider = str(firebase_claim.get("sign_in_provider") or "")
    email = decoded.get("email")
    is_anon = provider == "anonymous" or not email
    return AuthenticatedUser(
        uid=uid,
        is_anonymous=is_anon,
        email=str(email) if email else None,
        auth_mode="firebase_anonymous" if is_anon else "firebase_email",
    )


def get_current_user(request: Request) -> AuthenticatedUser:
    """FastAPI dependency resolving the active user scope for every API & SSE request."""
    auth_header = (request.headers.get("authorization") or "").strip()
    token: Optional[str] = None
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    elif request.query_params.get("token"):
        token = str(request.query_params.get("token")).strip()

    if token:
        return verify_firebase_id_token(token)

    if is_firebase_auth_required():
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Sign in anonymously or with email via Firebase Auth.",
        )

    session_id = (request.headers.get("x-session-id") or request.query_params.get("session_id") or "").strip()
    if session_id:
        return AuthenticatedUser(uid=sanitize_uid(session_id), is_anonymous=True, auth_mode="session_header")

    return AuthenticatedUser(uid="default", is_anonymous=True, auth_mode="default")
