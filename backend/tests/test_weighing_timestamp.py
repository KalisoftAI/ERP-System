"""Regression checks for exact weighing date/time preservation.

Plain asserts (no pytest dependency). Run from the backend directory:

    python tests/test_weighing_timestamp.py

Covers: schema normalization, authoritative storage with Gross/Tare/Net,
immutability across duplicates/retries/sync, and IST display derivation.
Nothing in this file touches a real database.
"""
import os
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.database import Base  # noqa: E402
from app.models import Product, ProductCategory, TareWeightSetting  # noqa: E402
from app.routers.production_records import _serialize_record, _serialize_txn  # noqa: E402
from app.schemas import WeighingTransactionIn  # noqa: E402
from app.services import weighing_service as ws  # noqa: E402

EXPECTED_UTC = datetime(2026, 11, 23, 8, 35, 33)


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _payload(**kw):
    base = dict(product="Test Film 400", size="400mm", box_number="1",
                production_date=date(2026, 11, 23), gross_weight=26.5,
                # Listed alias: an absent/unknown grade now stays PENDING.
                grade="hg", transaction_id="TS-1")
    base.update(kw)
    return WeighingTransactionIn(**base)


def test_schema_normalizes_weighing_instant_to_naive_utc():
    stamped = _payload(weighed_at="2026-11-23T14:05:33+05:30",
                       weighed_at_source="machine_TSPL")
    assert stamped.weighed_at == EXPECTED_UTC
    assert stamped.weighed_at_source == "MACHINE_TSPL"

    naive_ist = _payload(weighed_at="2026-11-23 14:05:33")
    assert naive_ist.weighed_at == EXPECTED_UTC

    explicit_utc = _payload(weighed_at="2026-11-23T08:35:33Z")
    assert explicit_utc.weighed_at == EXPECTED_UTC

    assert _payload().weighed_at is None        # never invent a timestamp here


def test_missing_timestamp_never_inherits_supplied_provenance():
    stamped, source = ws.resolve_weighing_instant(
        _payload(weighed_at_source="MACHINE_TSPL")
    )
    assert source == ws.WEIGH_SOURCE_ERP
    assert abs((datetime.utcnow() - stamped).total_seconds()) < 5


def test_ingest_anchors_timestamp_with_weights_and_ignores_later_replacements():
    db = _session()
    tare = TareWeightSetting(size="400mm", tare_weight=5.0, uom="kg")
    db.add(tare)
    db.flush()

    payload = _payload(weighed_at="2026-11-23T14:05:33+05:30",
                       weighed_at_source="MACHINE_TSPL")
    result = ws.ingest_weighing_transaction(db, payload, source=ws.SOURCE_MACHINE)
    assert result["ok"]
    txn, record = result["transaction"], result["record"]

    assert txn.weighed_at == EXPECTED_UTC == record.weighed_at
    assert txn.weighed_at_source == record.weighed_at_source == "MACHINE_TSPL"
    assert txn.gross_weight == record.gross_weight == 26.5
    assert txn.tare_weight == record.tare_weight == 5.0
    assert txn.net_weight == record.net_weight == 21.5

    # A replay/sync attempt carrying a different time must not mutate history.
    replay = _payload(weighed_at="2026-11-30T09:00:00Z",
                      weighed_at_source="ERP_RECEIVED")
    duplicate = ws.ingest_weighing_transaction(db, replay, source=ws.SOURCE_MACHINE)
    assert duplicate["duplicate"] is True
    assert txn.weighed_at == EXPECTED_UTC
    assert record.weighed_at == EXPECTED_UTC

    # Retry Sync fills stock only; the weighing instant stays unchanged.
    ws.reprocess_record(db, record)
    db.refresh(txn)
    db.refresh(record)
    assert txn.weighed_at == EXPECTED_UTC == record.weighed_at
    assert txn.net_weight == record.net_weight == 21.5


def test_pending_record_keeps_timestamp_and_tare_retry_does_not_change_it():
    db = _session()
    payload = _payload(weighed_at="2026-11-23T14:05:33+05:30",
                       weighed_at_source="BRIDGE_RECEIVED")
    result = ws.ingest_weighing_transaction(db, payload, source=ws.SOURCE_MACHINE)
    assert result["ok"]
    txn, record = result["transaction"], result["record"]
    assert record.net_weight is None and record.inventory_sync_status == ws.SYNC_PENDING
    assert record.weighed_at == EXPECTED_UTC

    db.add(TareWeightSetting(size="400mm", tare_weight=4.0, uom="kg"))
    ws.reprocess_record(db, record)
    db.refresh(txn)
    db.refresh(record)
    assert record.weighed_at == EXPECTED_UTC == txn.weighed_at
    assert txn.tare_weight == record.tare_weight == 4.0
    assert txn.net_weight == record.net_weight == 22.5


def test_failed_transaction_still_stores_exact_timestamp_and_gross():
    db = _session()
    payload = _payload(product="", item_code="",
                       weighed_at="2026-11-23T14:05:33+05:30",
                       weighed_at_source="BRIDGE_RECEIVED")
    result = ws.ingest_weighing_transaction(db, payload, source=ws.SOURCE_MACHINE)
    assert result["status"] == ws.TXN_FAILED
    txn = result["transaction"]
    assert txn.weighed_at == EXPECTED_UTC
    assert txn.gross_weight == 26.5
    assert txn.tare_weight is None and txn.net_weight is None
    assert result["record"] is None


def test_serializers_derive_ist_date_and_time_from_utc_storage():
    db = _session()
    result = ws.ingest_weighing_transaction(
        db, _payload(weighed_at="2026-11-23T14:05:33+05:30",
                     weighed_at_source="MACHINE_TSPL"),
        source=ws.SOURCE_MACHINE,
    )
    record_out = _serialize_record(result["record"])
    txn_out = _serialize_txn(result["transaction"])
    for out in (record_out, txn_out):
        assert out["weighed_at"] == "2026-11-23T08:35:33Z"
        assert out["weighing_date"] == "2026-11-23"
        assert out["weighing_time"] == "14:05:33"
        assert out["weighed_at_source"] == "MACHINE_TSPL"
    assert txn_out["gross_weight"] == 26.5
    assert txn_out["tare_weight"] is None
    assert record_out["net_weight"] is None   # no tare configured in this test


def test_csv_export_contains_weighing_columns():
    root = Path(__file__).resolve().parents[2]
    router = (root / "backend" / "app" / "routers" /
              "production_records.py").read_text(encoding="utf-8")
    assert '"Weighed At (UTC)"' in router
    assert '"Weighing Date (IST)"' in router
    assert '"Weighing Time (IST)"' in router
    assert 'display["weighed_at"]' in router


def test_frontend_displays_ist_weighing_columns():
    root = Path(__file__).resolve().parents[2]
    screen = (root / "frontend" / "src" / "components" /
              "ProductionRecords.jsx").read_text(encoding="utf-8")
    formatter = (root / "frontend" / "src" / "lib" /
                 "format.jsx").read_text(encoding="utf-8")
    assert screen.count("Weighing Date (IST)") >= 3
    assert screen.count("Weighing Time (IST)") >= 3
    assert "PENDING and FAILED" in screen
    assert "Asia/Kolkata" in formatter
    assert "fmtWeighDate" in screen and "fmtWeighTime" in screen


if __name__ == "__main__":
    test_schema_normalizes_weighing_instant_to_naive_utc()
    test_missing_timestamp_never_inherits_supplied_provenance()
    test_ingest_anchors_timestamp_with_weights_and_ignores_later_replacements()
    test_pending_record_keeps_timestamp_and_tare_retry_does_not_change_it()
    test_failed_transaction_still_stores_exact_timestamp_and_gross()
    test_serializers_derive_ist_date_and_time_from_utc_storage()
    test_csv_export_contains_weighing_columns()
    test_frontend_displays_ist_weighing_columns()
    print("Weighing timestamp self-check passed.")
