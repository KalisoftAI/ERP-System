"""Self-check for the standalone Bridge service credential.

Plain asserts (no pytest dependency). Run from the repository root:

    python backend/tests/test_bridge_auth.py

This exercises only the authentication helper; it never opens a database or
contacts Cloud Run.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from fastapi import HTTPException  # noqa: E402

from app.config import settings  # noqa: E402
from app.routers.production_records import _validate_bridge_token  # noqa: E402


def _status(auth: str | None) -> int:
    try:
        _validate_bridge_token(auth)
    except HTTPException as exc:
        return int(exc.status_code)
    return 200


def _set(raw: str, digest: str) -> None:
    settings.WEIGHING_BRIDGE_TOKEN = raw
    settings.WEIGHING_BRIDGE_TOKEN_SHA256 = digest


def test_bridge_auth():
    old = (settings.WEIGHING_BRIDGE_TOKEN,
           settings.WEIGHING_BRIDGE_TOKEN_SHA256)
    try:
        token = "rotated-töken"
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()

        _set("", "")
        assert _status(f"Bearer {token}") == 503

        _set(token, "")
        assert _status(f"Bearer {token}") == 200
        assert _status("Bearer wrong") == 401
        assert _status(None) == 401
        assert _status("Basic abc") == 401

        _set("", digest.upper())
        assert _status(f"Bearer {token}") == 200
        assert _status("Bearer wrong") == 401

        # Both values may be present during rotation; either must work.
        _set("new-rotated-token", digest)
        assert _status("Bearer new-rotated-token") == 200
        assert _status(f"Bearer {token}") == 200

        # A bad configured digest is a service misconfiguration, not a client
        # authentication failure.
        _set("", "not-a-sha256-digest")
        assert _status("Bearer anything") == 503
    finally:
        _set(*old)


if __name__ == "__main__":
    test_bridge_auth()
    print("Bridge auth test passed.")
