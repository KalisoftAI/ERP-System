"""Local pre-deploy readiness check for the barcode/weighing pipeline.

Runs without GCP credentials: temporary SQLite database, GCS uploads disabled,
and the GCS object path is verified locally instead of uploading.

From the repository root:

    python backend/scripts/predeploy_check.py
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent
BRIDGE_DIR = REPO_DIR / "bridge"
WORK_DIR = Path(tempfile.mkdtemp(prefix="kalika-predeploy-"))
logging.getLogger("dotenv.main").setLevel(logging.ERROR)

os.environ["DATABASE_URL"] = f"sqlite:///{WORK_DIR / 'predeploy.sqlite3'}"
os.environ["JWT_SECRET"] = "local-predeploy-only-secret"
os.environ["DEBUG"] = "true"
os.environ["GCS_LOG_UPLOAD_ENABLED"] = "false"
os.environ["LOG_DIR"] = str(WORK_DIR / "api-logs")
os.environ["LOG_FILE_NAME"] = "kalika-erp.jsonl"

MACHINE_PATHS = (
    "/production/machine/transactions",
    "/production/machine/frames",
    "/production/machine/heartbeat",
    "/production/machine/status",
)


def check_routes() -> None:
    sys.path.insert(0, str(BACKEND_DIR))
    from app.main import app

    registered = {route.path for route in app.routes}
    missing = [path for path in MACHINE_PATHS if path not in registered]
    if missing:
        raise AssertionError(f"machine routes not registered: {missing}")


def check_api_log_fields() -> None:
    sys.path.insert(0, str(BACKEND_DIR))
    from app.logging_setup import JsonFormatter, _LOG_FIELDS

    required = ("barcode", "transaction_id", "device_id", "machine_id", "parser_status")
    missing = [field for field in required if field not in _LOG_FIELDS]
    if missing:
        raise AssertionError(f"API log fields missing: {missing}")
    assert JsonFormatter is not None


def check_pipeline_tests() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_production_records.py", "-q"],
        cwd=str(BACKEND_DIR),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(f"pipeline tests failed:\n{result.stdout}\n{result.stderr}")
    print(f"  pipeline tests: {result.stdout.strip().splitlines()[-1]}")


def check_bridge_gcs_log() -> None:
    os.environ["LOG_DIR"] = str(WORK_DIR / "bridge-logs")
    os.environ["LOG_FILE_NAME"] = "bridge.jsonl"
    os.environ.setdefault("GCS_UPLOAD_ENABLED", "false")
    os.environ.setdefault("WEIGHING_ENVIRONMENT", "predeploy")
    os.environ.setdefault("DEVICE_ID", "USB-BARCODE-PREDEPLOY")
    os.environ.setdefault("GCS_BUCKET", "kalisoftai-datahub")
    os.environ.setdefault("GCS_LOG_PREFIX", "Kalika_inventory/Logs")

    sys.path.insert(0, str(BRIDGE_DIR))
    from config import BridgeConfig
    from logging_setup import BridgeLogger, GCSLogUploader

    config = BridgeConfig.from_env()
    logger = BridgeLogger(config)
    logger.event(
        "device.parse.succeeded",
        barcode="BC-USB-PREDEPLOY-001",
        transaction_id="TXN-PREDEPLOY-001",
        gross_weight="26.5",
        size="400mm",
        box_number="1",
    )
    log_file = logger.log_dir / config.log_file_name
    record = json.loads(log_file.read_text(encoding="utf-8").splitlines()[-1])
    for field, value in (
        ("barcode", "BC-USB-PREDEPLOY-001"),
        ("transaction_id", "TXN-PREDEPLOY-001"),
        ("gross_weight", "26.5"),
    ):
        if record.get(field) != value:
            raise AssertionError(f"bridge log missing {field}={value}: {record}")

    uploader = GCSLogUploader(config, logger.log_dir, logger)
    object_name = uploader._object_name(log_file, log_file.stat().st_ctime)
    prefix = (
        f"{config.gcs_log_prefix}/weighing/{config.weighing_environment}/"
        f"{config.device_id}/"
    )
    if not object_name.startswith(prefix) or not object_name.endswith("/bridge.jsonl"):
        raise AssertionError(f"unexpected GCS object path: {object_name}")
    print(f"  GCS object path (local check): gs://{config.gcs_bucket}/{object_name}")


def main() -> None:
    checks = (
        ("machine routes registered", check_routes),
        ("API log fields include barcode/transaction", check_api_log_fields),
        ("pipeline tests", check_pipeline_tests),
        ("bridge JSONL + GCS object path", check_bridge_gcs_log),
    )
    for label, check in checks:
        print(f"[check] {label}")
        check()
    print(f"PREDEPLOY_OK ({len(checks)} checks passed); workdir={WORK_DIR}")


if __name__ == "__main__":
    main()
