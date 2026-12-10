"""Google OIDC (SSO) helpers.

The ERP is a confidential client: client secret and state signing stay server-side.
Only pre-provisioned, active ERP users are allowed to sign in via SSO.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import jwt
import requests
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from ..config import settings

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPES = "openid email profile"


def build_state(redirect_uri: str) -> str:
    """Short-lived signed state binds the callback to its redirect URI."""
    payload = {
        "redirect_uri": redirect_uri,
        "nonce": secrets.token_hex(16),
        "exp": datetime.now(timezone.utc) + timedelta(seconds=settings.OAUTH_STATE_TTL_SECONDS),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def verify_state(state: str) -> str:
    try:
        payload = jwt.decode(state, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except jwt.InvalidTokenError as exc:
        raise ValueError("Invalid or expired SSO state") from exc
    redirect_uri = payload.get("redirect_uri")
    if not redirect_uri:
        raise ValueError("SSO state is missing its redirect URI")
    return str(redirect_uri)


def authorization_url(state: str, redirect_uri: str) -> str:
    params = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "state": state,
        "prompt": "select_account",
        "access_type": "online",
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def exchange_code(code: str, redirect_uri: str) -> dict:
    response = requests.post(
        TOKEN_URL,
        data={
            "code": code,
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=10,
    )
    if response.status_code != 200:
        raise ValueError("SSO code exchange failed")
    body = response.json()
    if not body.get("id_token"):
        raise ValueError("SSO provider did not return an ID token")
    return body


def verify_id_token(id_token: str) -> dict:
    try:
        info = google_id_token.verify_oauth2_token(
            id_token,
            google_requests.Request(),
            audience=settings.GOOGLE_CLIENT_ID,
        )
    except ValueError as exc:
        raise ValueError("Invalid SSO identity token") from exc
    if info.get("iss") not in (
        "accounts.google.com",
        "https://accounts.google.com",
        settings.GOOGLE_OIDC_ISSUER,
    ):
        raise ValueError("Untrusted SSO issuer")
    if not info.get("email") or not info.get("email_verified"):
        raise ValueError("SSO email is missing or unverified")
    return info
