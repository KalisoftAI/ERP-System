"""Authentication endpoints — password fallback + Google OIDC SSO."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import create_access_token, get_current_user, hash_password, verify_password
from ..config import settings
from ..database import get_db
from ..models import User
from ..schemas import (
    LoginRequest, SsoCallbackIn, SsoUrlOut, TokenOut, UserOut,
)
from ..services import oauth_service
from ..crud import write_audit

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


def _token_response(user: User, provider: str) -> TokenOut:
    return TokenOut(
        access_token=create_access_token(user),
        user=UserOut.model_validate(user),
        expires_in=settings.JWT_EXPIRE_MINUTES * 60,
        inactivity_seconds=settings.SESSION_INACTIVITY_MINUTES * 60,
        provider=provider,
    )


def _note_login(user: User, request: Request, provider: str) -> None:
    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = datetime.utcnow()
    user.last_login_ip = _client_ip(request)
    user.auth_provider = provider


@router.post("/login", response_model=TokenOut)
def login(
    body: LoginRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
):
    user = db.query(User).filter(User.username == body.username).first()
    now = datetime.utcnow()
    if user is not None and user.locked_until and user.locked_until > now:
        raise HTTPException(status.HTTP_423_LOCKED, "Account temporarily locked")
    if user is None or not verify_password(body.password, user.password_hash):
        if user is not None:
            user.failed_login_count = (user.failed_login_count or 0) + 1
            if user.failed_login_count >= settings.LOGIN_MAX_FAILURES:
                user.locked_until = now + timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
                user.failed_login_count = 0
            db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid username or password")
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Account is disabled")
    _note_login(user, request, "password")
    db.commit()
    write_audit(db, user, "LOGIN", "auth", None, f"User {user.username} logged in with password")
    return _token_response(user, "password")


@router.get("/sso/url", response_model=SsoUrlOut)
def sso_url():
    if not settings.SSO_ENABLED or not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_REDIRECT_URI:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "SSO is not configured")
    state = oauth_service.build_state(settings.GOOGLE_REDIRECT_URI)
    return SsoUrlOut(
        url=oauth_service.authorization_url(state, settings.GOOGLE_REDIRECT_URI),
        state=state,
    )


@router.post("/sso/callback", response_model=TokenOut)
def sso_callback(
    body: SsoCallbackIn,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
):
    if not settings.SSO_ENABLED:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "SSO is not configured")
    try:
        redirect_uri = oauth_service.verify_state(body.state)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if redirect_uri != settings.GOOGLE_REDIRECT_URI:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "SSO redirect URI mismatch")
    try:
        tokens = oauth_service.exchange_code(body.code, redirect_uri)
        info = oauth_service.verify_id_token(tokens["id_token"])
    except ValueError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc

    email = str(info["email"]).lower()
    user = db.scalar(select(User).where(func.lower(User.email) == email))
    if user is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "SSO email is not provisioned in ERP")
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Account is disabled")
    if user.locked_until and user.locked_until > datetime.utcnow():
        raise HTTPException(status.HTTP_423_LOCKED, "Account temporarily locked")
    user.sso_subject = str(info.get("sub") or "")[:255] or None
    _note_login(user, request, "google")
    db.commit()
    write_audit(db, user, "SSO_LOGIN", "auth", None,
                f"User {user.username} logged in with Google SSO")
    return _token_response(user, "google")


@router.post("/logout")
def logout(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    write_audit(db, user, "LOGOUT", "auth", None, f"User {user.username} logged out")
    return {"ok": True}


@router.get("/me", response_model=UserOut)
def me(user: Annotated[User, Depends(get_current_user)]):
    return user


@router.post("/change-password")
def change_password(
    body: dict,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
):
    old = body.get("old_password", "")
    new = body.get("new_password", "")
    if not verify_password(old, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect")
    if len(new) < settings.PASSWORD_MIN_LENGTH:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"New password must be at least {settings.PASSWORD_MIN_LENGTH} characters",
        )
    if not re.search(r"[A-Za-z]", new) or not re.search(r"\d", new):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "New password must contain both a letter and a digit",
        )
    user.password_hash = hash_password(new)
    user.password_changed_at = datetime.utcnow()
    db.commit()
    write_audit(db, user, "CHANGE_PASSWORD", "users", user.id)
    return {"ok": True}
