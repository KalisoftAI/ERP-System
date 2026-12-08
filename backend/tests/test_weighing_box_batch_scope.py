"""Regression: box-number duplicate scope must include batch + core size.

Production evidence (2026-12-05..07): box counters restart per batch/run and
all Stretch Film variants share one Product Master row (id 412). A uniqueness
key of (product_id, date, size, box_number) falsely rejected 54 legitimate
transactions. Genuine re-deliveries must still be rejected.

Plain asserts (no pytest). Run from the backend directory:

    python tests/test_weighing_box_batch_scope.py
"""
import os
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import (
    Product, ProductCategory, ProductSourceType, ProductionRecord,
    TareWeightSetting, WeighingTransaction,
)
from app.schemas import WeighingTransactionIn
from app.services import weighing_service as ws


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _product(db, model="STRETCH FIM - M"):
    p = Product(
        item_code="", model=model, name=model,
        category=ProductCategory.finished,
        source_type=ProductSourceType.manufactured,
        uom="KG", is_active=True,
    )
    db.add(p)
    db.flush()
    return p


def _tare(db, size="500", core=8, value=6.2):
    width, category, _ = ws.parse_sticker_size(size)
    s = TareWeightSetting(
        size=size, core_size_mm=core, tare_weight=value, uom="kg",
        is_active=True, notes="", created_by="test", updated_by="test",
        grade_type="HAND", category=category or "REGULAR",
        film_width_mm=width,
    )
    db.add(s)
    db.flush()
    return s


def _payload(*, box="1", batch="Batch No: A", size="500", product="STRETCH FILM - M",
             core=8, gross=26.0, uid="uid-a"):
    return WeighingTransactionIn(
        product=product, size=size, box_number=box, gross_weight=gross,
        production_date=date(2026, 12, 7), grade="hg", micron="23",
        core_size_mm=core, remark=batch, transaction_id=uid,
        machine_id="office-pc-bs44",
        weighed_at=datetime(2026, 12, 7, 8, 0, 0),
        weighed_at_source="MACHINE_ASCII",
    )


def _record(db, product, *, box="1", size="500", core=8, batch="Batch No: A"):
    r = ProductionRecord(
        box_number=box, product_id=product.id,
        product_name=product.model, machine_plu_name=product.model,
        size=size, core_size_mm=core, grade="hg", grade_type="HAND",
        category="REGULAR", film_width_mm=500, micron="23",
        production_date=date(2026, 12, 7),
        gross_weight=26.0, tare_weight=6.2, net_weight=19.8,
        remark=batch, inventory_sync_status=ws.SYNC_SYNCED,
        machine_transaction_id=None, created_by="test",
    )
    db.add(r)
    db.flush()
    return r


def test_find_box_conflict_different_batch_is_not_a_conflict():
    db = _session()
    p = _product(db)
    _record(db, p, batch="Batch No: A")
    hit = ws.find_box_conflict(
        db, product_id=p.id, production_date=date(2026, 12, 7),
        box_number="1", size="500", core_size_mm=8,
        batch_remark="Batch No: B",
    )
    assert hit is None, "a new batch reusing box number 1 must NOT be a duplicate"
    db.close()


def test_find_box_conflict_different_core_is_not_a_conflict():
    db = _session()
    p = _product(db)
    _record(db, p, core=8, batch="Batch No: A")
    hit = ws.find_box_conflict(
        db, product_id=p.id, production_date=date(2026, 12, 7),
        box_number="1", size="500", core_size_mm=12,
        batch_remark="Batch No: A",
    )
    assert hit is None, "a different core-size variant must not share box identity"
    db.close()


def test_find_box_conflict_identical_batch_core_still_detected():
    db = _session()
    p = _product(db)
    rec = _record(db, p, core=8, batch="Batch No: A")
    hit = ws.find_box_conflict(
        db, product_id=p.id, production_date=date(2026, 12, 7),
        box_number="1", size="500", core_size_mm=8,
        batch_remark="Batch No: A",
    )
    assert hit is not None and hit.id == rec.id, "genuine duplicate must still be rejected"
    db.close()


def test_ingest_two_batches_same_box_number_both_processed():
    db = _session()
    p = _product(db)
    _tare(db, "500", 8, 6.2)

    r1 = ws.ingest_weighing_transaction(
        db, _payload(box="1", batch="Batch No: A", uid="uid-A1"),
        source=ws.SOURCE_MACHINE, user_name="test",
    )
    r2 = ws.ingest_weighing_transaction(
        db, _payload(box="1", batch="Batch No: B", uid="uid-B1", gross=27.0),
        source=ws.SOURCE_MACHINE, user_name="test",
    )
    assert r1["ok"] is True and r1["status"] == ws.TXN_PROCESSED
    assert r2["ok"] is True and r2["status"] == ws.TXN_PROCESSED, r2["error"]
    assert r2["record"].gross_weight == 27.0
    assert r2["record"].net_weight == 20.8
    assert db.scalar(select(func.count()).select_from(ProductionRecord)) == 2
    db.close()


def test_same_batch_same_box_different_uid_is_still_rejected():
    db = _session()
    p = _product(db)
    _tare(db, "500", 8, 6.2)
    r1 = ws.ingest_weighing_transaction(
        db, _payload(box="1", batch="Batch No: A", uid="uid-A1"),
        source=ws.SOURCE_MACHINE, user_name="test",
    )
    assert r1["ok"] is True
    r2 = ws.ingest_weighing_transaction(
        db, _payload(box="1", batch="Batch No: A", uid="uid-A2", gross=27.0),
        source=ws.SOURCE_MACHINE, user_name="test",
    )
    assert r2["ok"] is False
    assert r2["conflict"] is True
    assert "already recorded" in r2["error"]
    assert db.scalar(select(func.count()).select_from(ProductionRecord)) == 1
    db.close()


def test_uid_repeat_delivery_still_deduped():
    db = _session()
    p = _product(db)
    _tare(db, "500", 8, 6.2)
    payload = _payload(box="1", batch="Batch No: A", uid="uid-A1")
    r1 = ws.ingest_weighing_transaction(db, payload, source=ws.SOURCE_MACHINE, user_name="test")
    r2 = ws.ingest_weighing_transaction(db, payload, source=ws.SOURCE_MACHINE, user_name="test")
    assert r1["ok"] is True
    assert r2["duplicate"] is True and r2["status"] == ws.TXN_DUPLICATE
    assert db.scalar(select(func.count()).select_from(ProductionRecord)) == 1
    db.close()


def test_retry_preview_matches_corrected_scope():
    """A FAILED txn blocked only by a different-batch record becomes eligible."""
    db = _session()
    p = _product(db)
    _tare(db, "500", 8, 6.2)
    _record(db, p, batch="Batch No: A")

    payload = _payload(box="1", batch="Batch No: B", uid="uid-B1", gross=27.0)
    txn = WeighingTransaction(
        transaction_uid=payload.transaction_id, machine_id="office-pc-bs44",
        source=ws.SOURCE_MACHINE, box_number="1",
        raw_payload=payload.model_dump_json(), status=ws.TXN_FAILED,
        error_message="Box number '1' is already recorded ... (production record #1)",
        gross_weight=27.0, production_date=date(2026, 12, 7),
    )
    db.add(txn)
    db.commit()

    result = ws.retry_failed_transaction(db, txn.id, dry_run=True)
    assert result["eligible"] is True, result["row"]["reason"]
    assert result["row"]["expected_net"] == 20.8
    assert result["dry_run"] is True
    # dry run must not change status or create records
    assert db.get(WeighingTransaction, txn.id).status == ws.TXN_FAILED
    assert db.scalar(select(func.count()).select_from(ProductionRecord)) == 1
    db.close()


if __name__ == "__main__":
    test_find_box_conflict_different_batch_is_not_a_conflict()
    test_find_box_conflict_different_core_is_not_a_conflict()
    test_find_box_conflict_identical_batch_core_still_detected()
    test_ingest_two_batches_same_box_number_both_processed()
    test_same_batch_same_box_different_uid_is_still_rejected()
    test_uid_repeat_delivery_still_deduped()
    test_retry_preview_matches_corrected_scope()
    print("Weighing box-batch scope regression tests passed.")
