"""Auth security tests: password fallback, lockout, Google SSO, upload guard."""
import os
import tempfile
from pathlib import Path

DB_PATH = Path(tempfile.gettempdir()) / "auth-security-test.sqlite3"
DB_PATH.unlink(missing_ok=True)
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH}"
os.environ.setdefault("JWT_SECRET", "auth-security-test-secret-32-bytes-minimum-long")
os.environ.setdefault("GCS_LOG_UPLOAD_ENABLED", "false")
os.environ.setdefault("DEBUG", "true")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.auth import hash_password  # noqa: E402
from app.config import settings  # noqa: E402
from app.database import Base, engine, SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User, UserRole  # noqa: E402
from app.routers import auth as auth_router  # noqa: E402


REQUESTED_SSO_EMAILS = ("kalikaenterprises@gmail.com", "sales.kalikaenterprises@gmail.com")


def _create_user(
    username: str, email: str, password: str = "oldpass123", is_active: bool = True,
    role: UserRole = UserRole.admin,
) -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        user = db.query(User).filter(User.username == username).first()
        if user:
            user.password_hash = hash_password(password)
            user.is_active = is_active
            user.role = role
            user.failed_login_count = 0
            user.locked_until = None
            db.commit()
            return
        db.add(User(
            username=username,
            email=email,
            full_name=username,
            password_hash=hash_password(password),
            role=role,
            is_active=is_active,
            failed_login_count=0,
            locked_until=None,
        ))
        db.commit()


def _mock_google(monkeypatch, email: str, subject: str) -> None:
    monkeypatch.setattr(settings, "SSO_ENABLED", True)
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "test-client")
    monkeypatch.setattr(settings, "GOOGLE_REDIRECT_URI", "http://localhost:5173/auth/callback")
    monkeypatch.setattr(auth_router.oauth_service, "verify_state", lambda _: "http://localhost:5173/auth/callback")
    monkeypatch.setattr(auth_router.oauth_service, "exchange_code", lambda *_: {"id_token": "test"})
    monkeypatch.setattr(auth_router.oauth_service, "verify_id_token", lambda _: {
        "email": email, "sub": subject, "email_verified": True,
    })


@pytest.fixture(scope="module")
def client():
    settings.DEBUG = True
    settings.JWT_SECRET = "auth-security-test-secret-32-bytes-minimum-long"
    Base.metadata.create_all(bind=engine)
    with TestClient(app) as test_client:
        yield test_client


def test_password_login_success_and_failure(client):
    _create_user("passworduser", "password@example.com")
    ok = client.post("/auth/login", json={"username": "passworduser", "password": "oldpass123"})
    assert ok.status_code == 200 and ok.json()["provider"] == "password"
    bad = client.post("/auth/login", json={"username": "passworduser", "password": "wrongpass"})
    assert bad.status_code == 401


def test_login_lockout_after_max_failures(client):
    _create_user("lockuser", "lock@example.com")
    for _ in range(settings.LOGIN_MAX_FAILURES):
        response = client.post("/auth/login", json={"username": "lockuser", "password": "wrong"})
        assert response.status_code == 401
    locked = client.post("/auth/login", json={"username": "lockuser", "password": "wrong"})
    assert locked.status_code == 423


def test_sso_url_disabled_by_default(client):
    response = client.get("/auth/sso/url")
    assert response.status_code == 404


def test_sso_callback_rejects_unknown_email(client, monkeypatch):
    _create_user("knownuser", "known@example.com")
    _mock_google(monkeypatch, "unknown@example.com", "google-unknown")
    response = client.post("/auth/sso/callback", json={"code": "abc", "state": "signed"})
    assert response.status_code == 403


def test_sso_callback_maps_preprovisioned_user(client, monkeypatch):
    _create_user("ssouser", "sso@example.com")
    _mock_google(monkeypatch, "sso@example.com", "google-123")
    response = client.post("/auth/sso/callback", json={"code": "abc", "state": "signed"})
    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "google"
    assert body["user"]["auth_provider"] == "google"
    assert body["user"]["sso_subject"] == "google-123"


def test_requested_google_emails_map_to_existing_users_without_duplicates(client, monkeypatch):
    for index, email in enumerate(REQUESTED_SSO_EMAILS):
        username = f"requested_sso_{index}"
        _create_user(username, email, role=UserRole.manager)
        with SessionLocal() as db:
            before = db.query(User).filter(User.email == email).count()
            original = db.query(User).filter(User.email == email).first()
            password_hash = original.password_hash
            role = original.role
            user_id = original.id
        _mock_google(monkeypatch, email, f"google-requested-{index}")
        response = client.post("/auth/sso/callback", json={"code": "abc", "state": "signed"})
        assert response.status_code == 200
        assert response.json()["user"]["email"] == email
        with SessionLocal() as db:
            after = db.query(User).filter(User.email == email).count()
            users = db.query(User).filter(User.email == email).all()
            assert before == after == 1 and len(users) == 1
            assert users[0].id == user_id
            assert users[0].password_hash == password_hash
            assert users[0].role == role
            assert users[0].auth_provider == "google"


def test_inactive_user_rejected_by_sso(client, monkeypatch):
    _create_user("inactive_sso", "inactive-sso@example.com", is_active=False)
    _mock_google(monkeypatch, "inactive-sso@example.com", "google-inactive")
    response = client.post("/auth/sso/callback", json={"code": "abc", "state": "signed"})
    assert response.status_code == 403


def test_change_password_enforces_policy(client):
    _create_user("policytest", "policy@example.com")
    token = client.post(
        "/auth/login", json={"username": "policytest", "password": "oldpass123"}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    short = client.post(
        "/auth/change-password",
        json={"old_password": "oldpass123", "new_password": "short"},
        headers=headers,
    )
    assert short.status_code == 400
    nodigit = client.post(
        "/auth/change-password",
        json={"old_password": "oldpass123", "new_password": "longpassword"},
        headers=headers,
    )
    assert nodigit.status_code == 400


def test_upload_size_guard_rejects_before_reading(client):
    response = client.post(
        "/orders/import",
        content=b"x",
        headers={"content-length": str(settings.UPLOAD_MAX_BYTES + 1)},
    )
    assert response.status_code == 413
