"""API auth and payload validation for the machine barcode endpoints."""
import os
import sys
import tempfile
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_DIR / "backend"
sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault(
    "DATABASE_URL",
    f"sqlite:///{Path(tempfile.gettempdir()) / 'hardware-api-test.sqlite3'}",
)
os.environ.setdefault("JWT_SECRET", "hardware-test-secret")
os.environ.setdefault("GCS_LOG_UPLOAD_ENABLED", "false")
os.environ.setdefault("DEBUG", "true")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)


def test_machine_transaction_requires_auth():
    response = client.post(
        "/production/machine/transactions",
        json={"size": "400mm", "box_number": "1", "gross_weight": 26.5},
    )
    assert response.status_code in (401, 403)


def test_machine_frame_requires_auth():
    response = client.post(
        "/production/machine/frames",
        json={"raw_text": "SIM", "parser_status": "RAW"},
    )
    assert response.status_code in (401, 403)


def test_health_is_public():
    response = client.get("/health")
    assert response.status_code == 200
