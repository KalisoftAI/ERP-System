"""Local laptop end-to-end test for the Kalika Weighing Bridge.

This test uses:
  * real Bridge TCP/queue/forwarder code;
  * the real ERP bridge endpoint and weighing_service business logic;
  * an IN-MEMORY SQLite ERP database (never the production Cloud SQL DB);
  * a local uvicorn server on an ephemeral port.

Run from the repository root:

    python bridge/tests/test_local_flow.py

Scenarios covered: Fixture A negative net, Fixture B net/stock, 400+400+303
chunks, one-byte chunks, duplicates, incomplete/disconnected frames, ERP
outage retry, Bridge restart recovery, missing 8 mm tare, and ERP Retry Sync.
"""
from __future__ import annotations

import json
import logging
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

BRIDGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BRIDGE_ROOT.parent
sys.path.insert(0, str(BRIDGE_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.auth import create_access_token  # noqa: E402
from app.config import settings  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.models import (  # noqa: E402
    Inventory, Product, ProductCategory, ProductionRecord, StockMovement,
    TareWeightSetting, User, UserRole, WeighingTransaction,
)
from app.routers import production_records  # noqa: E402
from fixtures import fixture_b_variant, load_erp_fixtures  # noqa: E402

from kalika_weighing_bridge import __version__  # noqa: E402
from kalika_weighing_bridge.bridge import WeighingBridge  # noqa: E402
from kalika_weighing_bridge.config import (  # noqa: E402
    BridgeConfig, ErpConfig, LoggingConfig, QueueConfig, ServerConfig,
)
from kalika_weighing_bridge.parser import make_transaction_id, parse_frame  # noqa: E402
from kalika_weighing_bridge.queue import (  # noqa: E402
    ACKED, ACKED_DUPLICATE, FAILED_REVIEW, PENDING, QueueStore,
)

BRIDGE_ID = "laptop-test-bs44"
TOKEN = "local-flow-bridge-token"


def _wait(predicate, timeout: float = 12.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def _silent_logger():
    logger = logging.getLogger("local-flow-test")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    return logger


def _send(port: int, chunks: list[bytes] | bytes) -> None:
    if isinstance(chunks, bytes):
        chunks = [chunks]
    with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
        for chunk in chunks:
            client.sendall(chunk)
            time.sleep(0.005)


def _new_erp_server(app: FastAPI, port: int):
    config = uvicorn.Config(app, host="127.0.0.1", port=port,
                            log_level="error", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="local-erp", daemon=True)
    thread.start()
    return server, thread


def _server_port(server: uvicorn.Server) -> int:
    sockets = server.servers[0].sockets if server.servers else []
    if not sockets:
        raise RuntimeError("Local ERP server has no listening socket")
    return int(sockets[0].getsockname()[1])


def _stop_server(server: uvicorn.Server, thread: threading.Thread) -> None:
    server.should_exit = True
    thread.join(timeout=10)


def _post(url: str, body: dict, token: str) -> tuple[int, dict]:
    request = urllib.request.Request(
        url, data=json.dumps(body, default=str).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {token}", "X-Bridge-Id": BRIDGE_ID},
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode() or "{}")


def test_complete_local_flow():
    fixtures = load_erp_fixtures()
    fixture_a = b"".join(fixtures.FIXTURE_A_CHUNKS)
    fixture_b = fixtures.SYNTHETIC_FIXTURE_B

    old_token, old_hash = settings.WEIGHING_BRIDGE_TOKEN, settings.WEIGHING_BRIDGE_TOKEN_SHA256
    settings.WEIGHING_BRIDGE_TOKEN = TOKEN
    settings.WEIGHING_BRIDGE_TOKEN_SHA256 = ""

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)

    with factory() as db:
        db.add(Product(item_code="SF-COMMON", model="STRETCH FILM",
                       name="STRETCH FILM", uom="KG",
                       category=ProductCategory.finished))
        db.add_all([
            TareWeightSetting(size="500", core_size_mm=6, tare_weight=4.0, uom="kg"),
            TareWeightSetting(size="500", core_size_mm=10, tare_weight=7.0, uom="kg"),
            TareWeightSetting(size="500", core_size_mm=12, tare_weight=8.0, uom="kg"),
        ])
        db.add(User(username="retry-user", email="retry@example.test",
                    full_name="Retry User", password_hash="not-used",
                    role=UserRole.admin, is_active=True))
        db.commit()

    app = FastAPI()
    app.dependency_overrides[get_db] = lambda: factory()
    app.include_router(production_records.router)

    bridge = None
    server = None
    server_thread = None
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        config = BridgeConfig(
            server=ServerConfig(host="127.0.0.1", port=0,
                                allowed_client_ips=("127.0.0.1",)),
            erp=ErpConfig(base_url="http://127.0.0.1:1",
                          api_path="/production/machine/bridge/transactions",
                          token_provider="text", token=TOKEN,
                          bridge_id=BRIDGE_ID, timeout_seconds=3),
            queue=QueueConfig(db_path=root / "queue.sqlite3",
                              retry_base_seconds=0.1, retry_max_seconds=0.4,
                              poll_seconds=0.05),
            logging=LoggingConfig(level="ERROR", directory=root / "logs"),
        )
        store = QueueStore(config.queue.db_path)

        def counts():
            with factory() as db:
                return (
                    db.scalar(select(func.count()).select_from(ProductionRecord)) or 0,
                    db.scalar(select(func.count()).select_from(StockMovement)
                              .where(StockMovement.ref_type == "production_record")) or 0,
                    db.scalar(select(func.count()).select_from(WeighingTransaction)) or 0,
                    float(db.scalar(select(func.coalesce(func.sum(Inventory.current_stock), 0.0))) or 0.0),
                )

        def wait_uid(uid: str, expected: set[str], timeout: float = 12.0):
            return _wait(lambda: (store.get(uid) or {}).get("status") in expected, timeout)

        try:
            server, server_thread = _new_erp_server(app, 0)
            assert _wait(lambda: server.started)
            port = _server_port(server)
            config = BridgeConfig(
                server=config.server,
                erp=ErpConfig(**{**config.erp.__dict__, "base_url": f"http://127.0.0.1:{port}"}),
                queue=config.queue, logging=config.logging,
            )

            bridge = WeighingBridge(config, _silent_logger())
            bridge.start()
            bridge_port = bridge.tcp.port

            # Unauthenticated bridge requests must be rejected.
            status, _ = _post(config.erp.url,
                              parse_frame(fixture_b).to_payload(transaction_id="auth-check"),
                              "wrong-token")
            assert status == 401

            # 2. Fixture B: net 26.680, one record, one stock movement.
            uid_b = make_transaction_id(BRIDGE_ID, fixture_b)
            _send(bridge_port, [fixture_b[i:i + 100] for i in range(0, len(fixture_b), 100)])
            assert wait_uid(uid_b, {ACKED}), store.get(uid_b)
            assert _wait(lambda: counts()[0] == 1)
            assert counts()[1] == 1 and abs(counts()[3] - 26.68) < 1e-9
            with factory() as db:
                rec = db.scalar(select(ProductionRecord))
                assert rec.core_size_mm == 6 and rec.tare_weight == 4.0
                assert abs(rec.net_weight - 26.68) < 1e-9

            # 1 + 3. Fixture A in real 400+400+303 chunks: negative net rejected.
            uid_a = make_transaction_id(BRIDGE_ID, fixture_a)
            _send(bridge_port, fixtures.FIXTURE_A_CHUNKS)
            assert wait_uid(uid_a, {FAILED_REVIEW}), store.get(uid_a)
            assert counts()[0] == 1 and counts()[1] == 1
            assert "below the configured tare" in store.get(uid_a)["last_response"]
            assert abs(counts()[3] - 26.68) < 1e-9

            # 5. Duplicate transaction: no second record or stock movement.
            _send(bridge_port, fixture_b)
            assert _wait(lambda: (store.get(uid_b) or {}).get("duplicate_count", 0) == 1)
            assert counts()[0] == 1 and counts()[1] == 1

            # 4. One-byte-at-a-time delivery reassembles the same raw frame.
            _send(bridge_port, [fixture_a[i:i + 1] for i in range(len(fixture_a))])
            assert _wait(lambda: (store.get(uid_a) or {}).get("duplicate_count", 0) == 1)
            assert counts()[0] == 1 and counts()[1] == 1

            # 6. Incomplete frame plus client disconnect is not queued.
            before_total = store.stats()["total"]
            _send(bridge_port, fixture_b[:200])
            assert _wait(lambda: bridge.tcp.status()["counters"]["incomplete_dropped"] >= 1)
            assert store.stats()["total"] == before_total

            # 7. ERP unavailable: frame is queued and retried when ERP returns.
            _stop_server(server, server_thread)
            server = None
            fixture_b7 = fixture_b_variant(box="7")
            uid_b7 = make_transaction_id(BRIDGE_ID, fixture_b7)
            _send(bridge_port, fixture_b7)
            assert wait_uid(uid_b7, {PENDING})
            assert counts()[0] == 1
            server, server_thread = _new_erp_server(app, port)
            assert _wait(lambda: server.started)
            assert wait_uid(uid_b7, {ACKED}), store.get(uid_b7)
            assert counts()[0] == 2 and counts()[1] == 2
            assert abs(counts()[3] - 53.36) < 1e-9

            # 8. Bridge restart recovers a pending item after another ERP outage.
            _stop_server(server, server_thread)
            server = None
            fixture_b8 = fixture_b_variant(box="8")
            uid_b8 = make_transaction_id(BRIDGE_ID, fixture_b8)
            _send(bridge_port, fixture_b8)
            assert wait_uid(uid_b8, {PENDING})
            bridge.stop()
            bridge = WeighingBridge(config, _silent_logger())
            bridge.start()
            bridge_port = bridge.tcp.port
            assert store.get(uid_b8)["status"] in {PENDING, "IN_FLIGHT"}
            server, server_thread = _new_erp_server(app, port)
            assert _wait(lambda: server.started)
            assert wait_uid(uid_b8, {ACKED}), store.get(uid_b8)
            assert counts()[0] == 3 and counts()[1] == 3

            # 9. Missing 8 mm tare: PENDING record, no tare/net/inventory.
            fixture_m = fixture_b_variant(suffix="M", box="9", gross="20.000")
            uid_m = make_transaction_id(BRIDGE_ID, fixture_m)
            _send(bridge_port, fixture_m)
            assert wait_uid(uid_m, {ACKED}), store.get(uid_m)
            assert _wait(lambda: counts()[0] == 4)
            with factory() as db:
                m_record = db.scalar(
                    select(ProductionRecord).where(ProductionRecord.core_size_mm == 8)
                )
                assert m_record is not None
                assert m_record.tare_weight is None and m_record.net_weight is None
                assert m_record.inventory_sync_status == "PENDING"
                movements_before_retry = counts()[1]
                stock_before_retry = counts()[3]
                record_id = m_record.id

            # 10. Configure 8 mm tare later and use ERP Retry Sync exactly once.
            with factory() as db:
                db.add(TareWeightSetting(size="500", core_size_mm=8,
                                         tare_weight=5.0, uom="kg"))
                db.commit()
            with factory() as db:
                retry_user = db.scalar(select(User).where(User.username == "retry-user"))
                jwt_token = create_access_token(retry_user)
            request = urllib.request.Request(
                f"{config.erp.base_url}/production/records/{record_id}/retry-sync",
                data=b"", method="POST",
                headers={"Authorization": f"Bearer {jwt_token}"},
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                retry_result = json.loads(response.read().decode())
            assert retry_result["inventory_sync_status"] == "SYNCED"
            assert retry_result["net_weight"] == 15.0
            assert retry_result["tare_weight"] == 5.0
            assert counts()[1] == movements_before_retry + 1
            assert abs(counts()[3] - (stock_before_retry + 15.0)) < 1e-9

            # Repeating Retry Sync must not post stock a second time.
            with urllib.request.urlopen(request, timeout=10) as response:
                json.loads(response.read().decode())
            assert counts()[1] == movements_before_retry + 1
            assert abs(counts()[3] - (stock_before_retry + 15.0)) < 1e-9

            assert bridge.status()["queue"]["total"] == store.stats()["total"]
            print("Local Bridge + ERP flow test passed (10 scenarios).")
        finally:
            if bridge is not None:
                bridge.stop()
            if server is not None and server_thread is not None:
                _stop_server(server, server_thread)
            settings.WEIGHING_BRIDGE_TOKEN = old_token
            settings.WEIGHING_BRIDGE_TOKEN_SHA256 = old_hash
            engine.dispose()


if __name__ == "__main__":
    test_complete_local_flow()
