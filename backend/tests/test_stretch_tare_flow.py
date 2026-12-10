"""Stretch Film tare-weight flow regression checks.

Plain asserts (no pytest dependency). Run from the backend directory:

    python tests/test_stretch_tare_flow.py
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
    StockMovement, TareWeightSetting, WeighingTransaction,
)
from app.schemas import WeighingTransactionIn
from app.services import weighing_service as ws
from app.services.product_core_mapping import find_existing_product
from app.services.product_core_size import derive_core_size_mm


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _product(db, model, *, uom="KG"):
    p = Product(
        item_code="", model=model, name=model,
        category=ProductCategory.finished,
        source_type=ProductSourceType.manufactured,
        uom=uom, is_active=True,
    )
    db.add(p)
    db.flush()
    return p


def _tare(db, size, core, value, *, grade_type="HAND", category="REGULAR"):
    width, detected_category, _ = ws.parse_sticker_size(size)
    s = TareWeightSetting(
        size=size, core_size_mm=core, tare_weight=value, uom="kg",
        is_active=True, notes="", created_by="test", updated_by="test",
        grade_type=grade_type, category=category or detected_category,
        film_width_mm=width,
    )
    db.add(s)
    db.flush()
    return s


def _payload(product, size, gross, box, uid):
    return WeighingTransactionIn(
        product=product, size=size, box_number=box, gross_weight=gross,
        production_date=date(2026, 12, 4), grade="hg", micron="23",
        transaction_id=uid, machine_id="office-pc-bs44",
        weighed_at=datetime(2026, 12, 4, 8, 0, 0),
        weighed_at_source="MACHINE_ASCII",
    )


def test_variant_mapping_and_core_derivation():
    assert derive_core_size_mm("STRETCH FILM - S") == 6
    assert derive_core_size_mm("STRETCH FILM - M") == 8
    assert derive_core_size_mm("STRETCH FILM - L") == 10
    assert derive_core_size_mm("STRETCH FILM - XL") == 12
    # Live machine spelling inconsistency is still recognized.
    assert derive_core_size_mm("STRETCH FIM - M") == 8


def test_all_variants_resolve_to_one_common_product():
    db = _session()
    common = _product(db, "STRETCH FILM")
    legacy = _product(db, "STRETCH FIM - M")

    for name in ("STRETCH FILM - S", "STRETCH FILM - M",
                 "STRETCH FILM - L", "STRETCH FILM - XL"):
        assert find_existing_product(db, name).id == common.id

    # Exact legacy row is reused rather than a duplicate being created.
    assert find_existing_product(db, "STRETCH FIM - M").id == legacy.id
    db.close()


def test_case_a_m_variant_tare_and_net():
    db = _session()
    product = _product(db, "STRETCH FIM - M")
    _tare(db, "500", 8, 6.2)

    result = ws.ingest_weighing_transaction(
        db, _payload("STRETCH FIM - M", "500", 26.0, "A1", "case-a"),
        source=ws.SOURCE_MACHINE, user_name="test",
    )
    record = result["record"]
    assert result["ok"] is True
    assert record.product_id == product.id
    assert record.core_size_mm == 8
    assert record.gross_weight == 26.0
    assert record.tare_weight == 6.2
    assert record.net_weight == 19.8
    db.close()


def test_case_b_xl_variant_tare_and_net():
    db = _session()
    _product(db, "STRETCH FILM")
    _tare(db, "300", 12, 9.0)

    result = ws.ingest_weighing_transaction(
        db, _payload("STRETCH FILM - XL", "300", 20.0, "B1", "case-b"),
        source=ws.SOURCE_MACHINE, user_name="test",
    )
    record = result["record"]
    assert result["ok"] is True
    assert record.core_size_mm == 12
    assert record.tare_weight == 9.0
    assert record.net_weight == 11.0
    db.close()


def _historical_record(db, *, size, gross, uid, raw_product):
    product = _product(db, "STRETCH FIM - M")
    width, category, display_size = ws.parse_sticker_size(size)
    txn = WeighingTransaction(
        transaction_uid=uid, machine_id="office-pc-bs44",
        source=ws.SOURCE_MACHINE, box_number="1",
        raw_payload=(
            '{"product": "' + raw_product + '", "size": "' + display_size + '", '
            '"gross_weight": ' + str(gross) + ', "box_number": "1", '
            '"grade": "hg"}'
        ),
        status=ws.TXN_PROCESSED,
    )
    db.add(txn)
    db.flush()
    rec = ProductionRecord(
        box_number="1", product_id=product.id,
        product_name=raw_product, machine_plu_name=raw_product,
        size=display_size, core_size_mm=None,
        grade="hg", grade_type="HAND", category=category,
        film_width_mm=width, micron="23",
        production_date=date(2026, 12, 4),
        gross_weight=gross, tare_weight=None, net_weight=None,
        inventory_sync_status=ws.SYNC_PENDING,
        inventory_sync_error="No tare weight configured",
        machine_transaction_id=txn.id, created_by="test",
    )
    db.add(rec)
    db.flush()
    txn.production_record_id = rec.id
    db.commit()
    return rec


def test_case_c_historical_recalculation_is_idempotent():
    db = _session()
    _tare(db, "300", 8, 6.2)
    rec = _historical_record(db, size="300", gross=29.8,
                             uid="hist-1", raw_product="STRETCH FIM - M")

    scope = {"eligible_ids": [rec.id], "manual_review_ids": []}
    preview = ws.recalculate_tare_missing(db, dry_run=True, scope=scope)
    assert preview["eligible_ids"] == [rec.id]
    assert preview["eligible_count"] == 1

    result = ws.recalculate_tare_missing(db, dry_run=False, scope=scope)
    assert result["updated_count"] == 1
    updated = result["updated"][0]
    assert updated["core_size_mm"] == 8
    assert updated["tare_weight"] == 6.2
    assert updated["net_weight"] == 23.6
    assert updated["gross_weight"] == 29.8

    movement_count = db.scalar(
        select(func.count()).select_from(StockMovement).where(
            StockMovement.ref_type == ws.REF_TYPE,
            StockMovement.ref_id == rec.id,
        )
    )
    assert movement_count == 1

    # Second run must not create another inventory movement.
    ws.reprocess_record(db, db.get(ProductionRecord, rec.id))
    movement_count = db.scalar(
        select(func.count()).select_from(StockMovement).where(
            StockMovement.ref_type == ws.REF_TYPE,
            StockMovement.ref_id == rec.id,
        )
    )
    assert movement_count == 1
    db.close()


def test_case_d_missing_tare_stays_pending():
    db = _session()
    rec = _historical_record(db, size="999", gross=20.0,
                             uid="hist-missing", raw_product="STRETCH FIM - M")

    result = ws.recalculate_tare_missing(
        db, dry_run=False,
        scope={"eligible_ids": [rec.id], "manual_review_ids": []})
    assert result["updated_count"] == 0
    assert result["eligible_count"] == 0

    assert rec.tare_weight is None
    assert rec.net_weight is None
    assert rec.inventory_sync_status == ws.SYNC_PENDING
    movement_count = db.scalar(
        select(func.count()).select_from(StockMovement).where(
            StockMovement.ref_type == ws.REF_TYPE,
            StockMovement.ref_id == rec.id,
        )
    )
    assert movement_count == 0
    db.close()


if __name__ == "__main__":
    test_variant_mapping_and_core_derivation()
    test_all_variants_resolve_to_one_common_product()
    test_case_a_m_variant_tare_and_net()
    test_case_b_xl_variant_tare_and_net()
    test_case_c_historical_recalculation_is_idempotent()
    test_case_d_missing_tare_stays_pending()
    print("Stretch Film tare flow tests passed.")
