"""Better Auth sidecar integration for FastAPI."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import requests
from fastapi import HTTPException, Request

from tools import load_env_config

BETTER_AUTH_INTERNAL_URL = "http://127.0.0.1:3001"


def get_better_auth_internal_url() -> str:
    cfg = load_env_config()
    port = cfg.get("better_auth_port") or "3001"
    host = cfg.get("better_auth_internal_host") or "127.0.0.1"
    return f"http://{host}:{port}".rstrip("/")


def is_google_oauth_configured() -> bool:
    cfg = load_env_config()
    return bool(cfg.get("google_client_id") and cfg.get("google_client_secret"))


def is_https_request(request: Request) -> bool:
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return forwarded_proto == "https" or request.url.scheme == "https"


def _request_origin(request: Request) -> str:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    ).split(",")[0].strip()
    return f"{proto}://{host}".rstrip("/")


def get_google_redirect_uri(request: Request) -> str:
    cfg = load_env_config()
    base = (cfg.get("better_auth_url") or _request_origin(request)).rstrip("/")
    parsed = urlparse(base)
    if not parsed.scheme:
        base = _request_origin(request)
    return f"{base}/api/auth/callback/google"


def _forwarded_auth_headers(request: Request) -> dict[str, str]:
    headers: dict[str, str] = {}
    for key in ("cookie", "origin", "host", "x-forwarded-proto", "x-forwarded-host", "user-agent"):
        val = request.headers.get(key)
        if val:
            headers[key] = val
    return headers


def get_current_user(request: Request) -> dict[str, Any] | None:
    """Validate the Better Auth session cookie via Better Auth's /api/auth/get-session endpoint."""
    if not request.headers.get("cookie"):
        return None
    base = get_better_auth_internal_url()
    try:
        resp = requests.get(
            f"{base}/api/auth/get-session",
            headers=_forwarded_auth_headers(request),
            timeout=10,
        )
    except requests.RequestException:
        return None

    if not resp.ok:
        return None
    data = resp.json()
    if not isinstance(data, dict):
        return None
    user = data.get("user")
    if not isinstance(user, dict) or not user.get("id"):
        return None
    if user.get("banned"):
        return None
    return user


def require_current_user(request: Request) -> dict[str, Any]:
    user = get_current_user(request)
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Authentication required. Please sign in with Gmail.",
        )
    return user


def get_gmail_sender_record(request: Request) -> dict[str, Any] | None:
    """Fetch a fresh Google access token for the current Better Auth user via Better Auth."""
    if not request.headers.get("cookie"):
        return None
    base = get_better_auth_internal_url()
    try:
        resp = requests.get(
            f"{base}/internal/gmail-token",
            headers=_forwarded_auth_headers(request),
            timeout=15,
        )
    except requests.RequestException:
        return None
    if not resp.ok:
        return None
    payload = resp.json()
    user = payload.get("user") or {}
    access_token = (payload.get("access_token") or "").strip()
    if not user.get("email") or not access_token:
        return None
    scopes = payload.get("scopes") or []
    return {
        "id": user.get("id"),
        "email": user.get("email"),
        "access_token": access_token,
        "token_expiry": payload.get("access_token_expires_at"),
        "scopes": scopes,
        "has_gmail_send": bool(
            payload.get("has_gmail_send")
            or "https://www.googleapis.com/auth/gmail.send" in scopes
        ),
    }
