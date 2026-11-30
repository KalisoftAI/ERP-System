"""Self-check for the Galaxy BS44 TCP receiver.

Runs an ephemeral-port receiver with an IN-MEMORY SQLite database. It never
touches the ERP database and never opens port 8234. Run from the backend dir:

    python tests/test_weighing_tcp.py
"""
import os
import socket
import sys
import tempfile
import time
from pathlib import Path

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.database import Base  # noqa: E402
from app.models import (  # noqa: E402
    Inventory, MachineConnection, Product, ProductCategory,
    ProductionRecord, TareWeightSetting,
)
from app.services import machine_integration as mi  # noqa: E402
from app.services import weighing_service as ws  # noqa: E402
from app.services.weighing_tcp import WeighingTcpReceiver  # noqa: E402
from test_tspl_parser import SYNTHETIC_FIXTURE_B  # noqa: E402


def _wait_until(predicate, timeout_seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_tcp_receiver_end_to_end():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False,
                           future=True)

    with factory() as db:
        db.add(Product(item_code="SF-COMMON", model="STRETCH FILM",
                       name="STRETCH FILM", uom="KG",
                       category=ProductCategory.finished))
        db.add(TareWeightSetting(size="500", core_size_mm=6,
                                 tare_weight=4.0, uom="kg"))
        db.add(MachineConnection(name="Weighing Machine 1",
                                 connection_type="TCP_IP",
                                 status=mi.STATUS_AWAITING))
        db.commit()

    with tempfile.TemporaryDirectory() as folder:
        raw_log = Path(folder) / "frames.log"
        receiver = WeighingTcpReceiver(
            host="127.0.0.1", port=0, session_factory=factory,
            raw_log_path=str(raw_log), log_hex_bytes=64, idle_timeout=3,
        )
        try:
            started = receiver.start()
            assert started["running"] and started["port"] > 0
            assert receiver.status()["mode"] == "TCP_SERVER"

            # Converter sends PackLen=400 chunks; split the synthetic job
            # arbitrarily to exercise the per-connection frame buffer.
            with socket.create_connection(("127.0.0.1", started["port"]), timeout=3) as sock:
                for part in (SYNTHETIC_FIXTURE_B[:120],
                             SYNTHETIC_FIXTURE_B[120:300],
                             SYNTHETIC_FIXTURE_B[300:]):
                    sock.sendall(part)

                assert _wait_until(
                    lambda: receiver.status()["counters"]["processed"] == 1
                ), receiver.status()
                # Exact same bytes replayed: counted as a duplicate, no second box.
                sock.sendall(SYNTHETIC_FIXTURE_B)
                assert _wait_until(
                    lambda: receiver.status()["counters"]["duplicates"] == 1
                ), receiver.status()

            state = receiver.status()
            assert state["counters"]["frames_received"] == 2
            assert state["counters"]["failed"] == 0
            assert state["last_peer"].startswith("127.0.0.1:")
            assert "box=6 core=6" in " ".join(state["recent_events"])
        finally:
            stopped = receiver.stop()
            assert stopped["running"] is False

        log_text = raw_log.read_text(encoding="utf-8")
        assert log_text.count("peer=127.0.0.1:") == 2
        assert "bytes=" in log_text and "txid=BS44-" in log_text

    with factory() as db:
        records = db.scalars(select(ProductionRecord)).all()
        assert len(records) == 1
        record = records[0]
        assert record.product_name == "STRETCH FILM"
        assert record.core_size_mm == 6
        assert record.tare_weight == 4.0
        assert abs(record.net_weight - 26.68) < 1e-9
        assert record.inventory_sync_status == ws.SYNC_SYNCED
        inventory = db.scalar(select(Inventory))
        assert inventory is not None and abs(inventory.current_stock - 26.68) < 1e-9
        connection = db.scalar(select(MachineConnection))
        assert connection is not None and connection.last_seen_at is not None


if __name__ == "__main__":
    test_tcp_receiver_end_to_end()
    print("Weighing TCP receiver self-check passed.")
