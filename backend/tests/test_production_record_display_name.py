"""Production Records display-name regression checks.

Plain asserts (no pytest dependency). Run from the backend directory:

    python tests/test_production_record_display_name.py

Covers S/M/L/XL display names from the original machine PLU in raw_payload,
while the common Product ID/master mapping remains unchanged.
"""
import json
import os
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import (
    Product, ProductCategory, ProductSourceType, ProductionRecord,
    TareWeightSetting, WeighingTransaction,
)
from app.routers.production_records import (
    _apply_filters, _display_product_name, _serialize_record,
)
from app.schemas import WeighingTransactionIn
from app.services import weighing_service as ws


VARIANTS = {
    "STRETCH FILM - S": 6,
    "STRETCH FILM - M": 8,
    "STRETCH FILM - L": 10,
    "STRETCH FILM - XL": 12,
}
TARE_BY_CORE = {6: 4.0, 8: 6.2, 10: 7.0, 12: 8.0}


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _product(db, model):
    p = Product(
        item_code="", model=model, name=model,
        category=ProductCategory.finished,
        source_type=ProductSourceType.manufactured,
        uom="KG", is_active=True,
    )
    db.add(p)
    db.flush()
    return p


def _tare(db, size, core, value):
    s = TareWeightSetting(
        size=size, core_size_mm=core, tare_weight=value, uom="kg",
        is_active=True, notes="", created_by="test", updated_by="test",
    )
    db.add(s)
    return s


def _historical_record(db, product, variant, box, uid):
    txn = WeighingTransaction(
        transaction_uid=uid, machine_id="office-pc-bs44",
        source=ws.SOURCE_MACHINE, box_number=box,
        raw_payload=json.dumps({"product": variant, "size": "250"}),
        status=ws.TXN_PROCESSED, production_date=date(2026, 12, 4),
        gross_weight=30.0,
    )
    db.add(txn)
    db.flush()
    rec = ProductionRecord(
        box_number=box, product_id=product.id,
        product_name=product.model, size="250",
        core_size_mm=VARIANTS[variant], grade="hg", micron="23",
        production_date=date(2026, 12, 4), gross_weight=30.0,
        tare_weight=4.0, net_weight=26.0,
        inventory_sync_status=ws.SYNC_SYNCED,
        machine_transaction_id=txn.id, created_by="test",
    )
    db.add(rec)
    db.flush()
    txn.production_record_id = rec.id
    db.commit()
    return rec


def test_historical_records_display_original_plu_name():
    db = _session()
    common = _product(db, "STRETCH FIM - M")

    for index, (variant, core) in enumerate(VARIANTS.items(), start=1):
        rec = _historical_record(db, common, variant, str(index), f"hist-{index}")
        out = _serialize_record(db.get(ProductionRecord, rec.id))
        assert out["product_name"] == variant
        assert out["product_id"] == common.id
        assert out["product"]["model"] == "STRETCH FIM - M"
        assert out["core_size_mm"] == core
        assert out["net_weight"] == 26.0
    db.close()


def test_new_records_display_original_plu_name():
    db = _session()
    common = _product(db, "STRETCH FILM")
    for core, tare in TARE_BY_CORE.items():
        _tare(db, "500", core, tare)
    db.commit()

    for index, (variant, core) in enumerate(VARIANTS.items(), start=1):
        payload = WeighingTransactionIn(
            product=variant, size="500", box_number=str(index),
            gross_weight=26.0, production_date=date(2026, 12, 4),
            grade="hg", micron="23", transaction_id=f"new-{index}",
            machine_id="office-pc-bs44",
            weighed_at=datetime(2026, 12, 4, 8, 0, 0),
            weighed_at_source="MACHINE_ASCII",
        )
        result = ws.ingest_weighing_transaction(
            db, payload, source=ws.SOURCE_MACHINE, user_name="test"
        )
        assert result["ok"] is True
        rec = db.get(ProductionRecord, result["record"].id)
        out = _serialize_record(rec)
        assert out["product_name"] == variant
        assert out["product_id"] == common.id
        assert out["core_size_mm"] == core
        assert out["tare_weight"] == TARE_BY_CORE[core]
        assert out["net_weight"] == round(26.0 - TARE_BY_CORE[core], 3)
    db.close()


def test_display_name_falls_back_to_stored_name():
    db = _session()
    product = _product(db, "STRETCH FIM - M")
    rec = ProductionRecord(
        box_number="99", product_id=product.id, product_name=product.model,
        size="250", core_size_mm=8, production_date=date(2026, 12, 4),
        gross_weight=30.0, tare_weight=6.2, net_weight=23.8,
        inventory_sync_status=ws.SYNC_SYNCED, created_by="test",
    )
    db.add(rec)
    db.commit()
    assert _display_product_name(db.get(ProductionRecord, rec.id)) == "STRETCH FIM - M"
    assert _serialize_record(db.get(ProductionRecord, rec.id))["product_name"] == "STRETCH FIM - M"
    db.close()


def test_search_matches_original_plu_name():
    db = _session()
    common = _product(db, "STRETCH FIM - M")
    _historical_record(db, common, "STRETCH FILM - S", "1", "search-1")
    stmt = _apply_filters(
        select(ProductionRecord), search="STRETCH FILM - S",
        product_id=None, size="", grade="", date_from="", date_to="",
        sync_status="", record_status="",
    )
    rows = db.scalars(stmt).all()
    assert len(rows) == 1
    assert _serialize_record(rows[0])["product_name"] == "STRETCH FILM - S"
    db.close()


if __name__ == "__main__":
    test_historical_records_display_original_plu_name()
    test_new_records_display_original_plu_name()
    test_display_name_falls_back_to_stored_name()
    test_search_matches_original_plu_name()
    print("Production record display-name tests passed.")
