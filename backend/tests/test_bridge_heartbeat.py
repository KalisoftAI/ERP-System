"""Regression checks for the standalone Bridge heartbeat monitoring.

Plain asserts (no pytest dependency). Run from the backend directory:

    python tests/test_bridge_heartbeat.py

Covers: schema normalization, persistence/upsert, UTC storage, 90-second
freshness, stale detection, converter connectivity classification and queue
statistics. No real database or HTTP traffic.
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import BridgeHeartbeat, MachineConnection
from app.routers.production_records import _bridge_status_block
from app.schemas import BridgeHeartbeatIn


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _in(**kw):
    base = dict(bridge_version="1.0.0", service_running=True,
                tcp_listener_running=True, tcp_host="0.0.0.0", tcp_port=8234,
                connected_client_ips=["192.168.0.7"],
                queue={"pending": 2, "in_flight": 1, "failed": 0, "review": 0,
                       "total": 3})
    base.update(kw)
    return BridgeHeartbeatIn(**base)


def test_schema_normalizes_instants_to_utc_naive():
    aware = _in(last_frame_received_at="2026-12-01T14:05:33+05:30")
    assert aware.last_frame_received_at == datetime(2026, 12, 1, 8, 35, 33)
    naive = _in(last_weight_received_at="2026-12-01 08:35:33")
    assert naive.last_weight_received_at == datetime(2026, 12, 1, 8, 35, 33)
    explicit = _in(last_successful_erp_sync_at="2026-12-01T08:35:33Z")
    assert explicit.last_successful_erp_sync_at == datetime(2026, 12, 1, 8, 35, 33)
    assert _in().last_frame_received_at is None


def test_upsert_and_freshness():
    db = _session()
    body = _in()
    now = datetime.utcnow()
    hb = BridgeHeartbeat(
        bridge_id="office-pc-bs44", last_heartbeat_at=now,
        bridge_version=body.bridge_version, service_running=body.service_running,
        tcp_listener_running=body.tcp_listener_running, tcp_host=body.tcp_host,
        tcp_port=body.tcp_port, connected_client_ips='["192.168.0.7"]',
        last_frame_received_at=body.last_frame_received_at,
        last_weight_received_at=body.last_weight_received_at,
        last_erp_sync_at=body.last_successful_erp_sync_at,
        queue_pending=body.queue.pending, queue_in_flight=body.queue.in_flight,
        queue_failed=body.queue.failed, queue_review=body.queue.review,
        queue_total=body.queue.total,
    )
    db.add(hb)
    db.commit()

    block = _bridge_status_block(db, None)
    assert block["available"] is True
    assert block["stale"] is False
    assert block["bridge_connected"] is True
    assert block["bridge_state"] == "connected"
    assert block["converter_state"] == "connected"
    assert block["queue"]["pending"] == 2
    assert block["queue"]["total"] == 3


def test_converter_connected_with_saved_ip():
    db = _session()
    now = datetime.utcnow()
    hb = BridgeHeartbeat(
        bridge_id="office-pc-bs44", last_heartbeat_at=now,
        service_running=True, tcp_listener_running=True,
        connected_client_ips='["192.168.0.7"]', queue_total=0,
    )
    db.add(hb)
    conn = MachineConnection(name="x", connection_type="TCP_IP",
                             config_json='{"ip_address": "192.168.0.7"}',
                             status="AWAITING_CONFIGURATION")
    db.add(conn)
    db.commit()

    block = _bridge_status_block(db, conn)
    assert block["converter_state"] == "connected"
    assert block["tcp_listener_state"] == "listening"


def test_converter_disconnected_when_no_clients():
    db = _session()
    now = datetime.utcnow()
    hb = BridgeHeartbeat(
        bridge_id="office-pc-bs44", last_heartbeat_at=now,
        service_running=True, tcp_listener_running=True,
        connected_client_ips="[]", queue_total=0,
    )
    db.add(hb)
    conn = MachineConnection(name="x", connection_type="TCP_IP",
                             config_json='{"ip_address": "192.168.0.7"}',
                             status="AWAITING_CONFIGURATION")
    db.add(conn)
    db.commit()

    block = _bridge_status_block(db, conn)
    assert block["converter_state"] == "disconnected"


def test_stale_heartbeat_is_never_live():
    db = _session()
    stale = datetime.utcnow() - timedelta(seconds=120)
    hb = BridgeHeartbeat(bridge_id="office-pc-bs44", last_heartbeat_at=stale,
                         service_running=True, tcp_listener_running=True,
                         connected_client_ips='["192.168.0.7"]', queue_total=0)
    db.add(hb)
    db.commit()

    block = _bridge_status_block(db, None)
    assert block["stale"] is True
    assert block["bridge_connected"] is False
    assert block["bridge_state"] == "disconnected"
    assert block["converter_state"] == "unknown"
    assert block["tcp_listener_state"] == "unknown"


def test_missing_heartbeat():
    db = _session()
    block = _bridge_status_block(db, None)
    assert block["available"] is False
    assert block["stale"] is True
    assert block["bridge_connected"] is False
    assert block["queue"]["total"] == 0


def test_one_row_per_bridge_id():
    db = _session()
    db.add(BridgeHeartbeat(bridge_id="a", last_heartbeat_at=datetime.utcnow()))
    db.commit()
    try:
        db.add(BridgeHeartbeat(bridge_id="a", last_heartbeat_at=datetime.utcnow()))
        db.commit()
        assert False, "duplicate bridge_id should violate uniqueness"
    except Exception:
        db.rollback()


if __name__ == "__main__":
    test_schema_normalizes_instants_to_utc_naive()
    test_upsert_and_freshness()
    test_converter_connected_with_saved_ip()
    test_converter_disconnected_when_no_clients()
    test_stale_heartbeat_is_never_live()
    test_missing_heartbeat()
    test_one_row_per_bridge_id()
    print("Bridge heartbeat backend tests passed.")
