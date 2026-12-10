"""Stretch Film category/tare/retry/e2e regression checks.

Plain asserts (no pytest dependency). Run from the backend directory:

    python tests/test_stretch_categories.py

No production data is touched; all sessions are in-memory SQLite.
"""
import json
import os
import sys
from datetime import date, datetime
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import (
    Product, ProductCategory, ProductSourceType, ProductionRecord,
    StockMovement, TareWeightSetting, WeighingTransaction,
)
from app.routers.production_records import _display_product_name, _serialize_record
from app.schemas import WeighingTransactionIn
from app.services import weighing_service as ws


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _product(db, model="STRETCH FILM", *, uom="KG"):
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
    width, detected, _ = ws.parse_sticker_size(size)
    s = TareWeightSetting(
        size=size, core_size_mm=core, tare_weight=value, uom="kg",
        is_active=True, notes="", created_by="test", updated_by="test",
        grade_type=grade_type, category=category or detected,
        film_width_mm=width,
    )
    db.add(s)
    db.flush()
    return s


def _payload(product, size, gross, box, uid, *, grade="hg", core=None):
    return WeighingTransactionIn(
        product=product, size=size, box_number=box, gross_weight=gross,
        production_date=date(2026, 12, 5), grade=grade, micron="23",
        core_size_mm=core, transaction_id=uid, machine_id="office-pc-bs44",
        weighed_at=datetime(2026, 12, 5, 8, 0, 0),
        weighed_at_source="MACHINE_ASCII",
    )


def _failed_txn(db, uid, *, product, size, core, gross, grade, box):
    raw = {
        "product": product, "size": size, "core_size_mm": core,
        "gross_weight": gross, "box_number": box, "grade": grade,
        "micron": "23", "production_date": "2026-12-05",
        "transaction_id": uid, "machine_id": "office-pc-bs44",
        "weighed_at": "2026-12-05 08:00:00",
        "weighed_at_source": "MACHINE_ASCII",
    }
    txn = WeighingTransaction(
        transaction_uid=uid, machine_id="office-pc-bs44",
        source=ws.SOURCE_MACHINE, box_number=box,
        production_date=date(2026, 12, 5), gross_weight=gross,
        raw_payload=json.dumps(raw), status=ws.TXN_FAILED,
        error_message="No existing product master found for '" + product + "'",
    )
    db.add(txn)
    db.flush()
    return txn


def test_size_category_normalization():
    assert ws.parse_sticker_size("500")[:2] == (500, "REGULAR")
    assert ws.parse_sticker_size("500 PRK")[:2] == (500, "PRINTING")
    assert ws.parse_sticker_size("500 P.R.K.")[:2] == (500, "PRINTING")
    assert ws.parse_sticker_size("500 PRK.")[:2] == (500, "PRINTING")
    assert ws.parse_sticker_size("500 Maxion")[:2] == (500, "MAXION")
    assert ws.parse_sticker_size("500 SP")[:2] == (500, "SP")
    assert ws.parse_sticker_size("500 prk")[2] == "500 prk"  # original text preserved
    assert ws.effective_tare_category("PRINTING") == "REGULAR"
    assert ws.effective_tare_category("MAXION") == "MAXION"
    assert ws.effective_tare_category("SP") == "SP"


def test_grade_type_derivation():
    assert ws.derive_grade_type({"grade": "hg"}) == "HAND"
    assert ws.derive_grade_type({"grade": "HG"}) == "HAND"
    # Strict whitelist: unlisted legacy aliases and empty/unknown grades stay
    # PENDING for manual review (centralized normalizer, no Hand fallback).
    assert ws.derive_grade_type({"grade": "Higher"}) == "UNKNOWN"
    assert ws.derive_grade_type({"grade": "m/g"}) == "UNKNOWN"
    assert ws.derive_grade_type({"grade": "mg"}) == "MACHINE"
    assert ws.derive_grade_type({"grade": "23"}) == "UNKNOWN"
    assert ws.derive_grade_type({"grade_type": "MACHINE"}) == "MACHINE"
    assert ws.derive_grade_type({}) == "UNKNOWN"
    assert ws.derive_grade_type({"grade": ""}) == "UNKNOWN"


def test_regular_and_prk_share_tare():
    db = _session()
    _product(db)
    setting = _tare(db, "500", 8, 6.2)
    assert ws.find_tare_setting(db, "500", 8).id == setting.id
    assert ws.find_tare_setting(db, "500 PRK", 8).id == setting.id
    assert ws.find_tare_setting(db, "500 P.R.K.", 8).id == setting.id
    assert ws.find_tare_setting(db, "500 PRK", 8, category="PRINTING").id == setting.id
    db.close()


def test_maxion_sp_and_machine_are_independent():
    db = _session()
    _product(db)
    regular = _tare(db, "500", 12, 8.0)
    maxion = _tare(db, "500 Maxion", 12, 7.5, category="MAXION")
    sp = _tare(db, "500 SP", 12, 7.0, category="SP")
    machine = _tare(db, "500 MACHINE", 12, 1.2, grade_type="MACHINE", category="REGULAR")
    # A Maxion/SP sticker resolves to its OWN category, never to Regular.
    assert ws.find_tare_setting(db, "500 Maxion", 12).id == maxion.id
    assert ws.find_tare_setting(db, "500 Maxion", 12, category="MAXION").id == maxion.id
    assert ws.find_tare_setting(db, "500 SP", 12).id == sp.id
    assert ws.find_tare_setting(db, "500", 12, grade_type="MACHINE").id == machine.id
    assert ws.find_tare_setting(db, "500", 12, grade_type="HAND").id == regular.id
    # An ambiguous grade never silently adopts a Hand Grade tare.
    assert ws.find_tare_setting(db, "500", 12, grade_type="UNKNOWN") is None
    db.close()


def test_all_variants_display_exact_sticker_plu_and_core():
    db = _session()
    product = _product(db)
    for core in (6, 8, 10, 12):
        _tare(db, "500", core, 4.0 + core / 2)
    expected = [
        ("STRETCH FILM - S", 6),
        ("STRETCH FILM - M", 8),
        ("STRETCH FILM - L", 10),
        ("STRETCH FILM - XL", 12),
    ]
    for i, (name, core) in enumerate(expected, start=1):
        result = ws.ingest_weighing_transaction(
            db, _payload(name, "500", 26.0, str(i), f"variant-{i}"),
            source=ws.SOURCE_MACHINE, user_name="test",
        )
        assert result["ok"] is True
        rec = result["record"]
        assert rec.product_id == product.id
        assert rec.machine_plu_name == name
        assert rec.core_size_mm == core
        out = _serialize_record(rec)
        assert out["product_name"] == name
        assert out["machine_plu_name"] == name
        assert (out["product"] or {}).get("model") == "STRETCH FILM"
    db.close()


def test_prk_ingest_does_not_create_duplicate_setting():
    db = _session()
    _product(db)
    _tare(db, "500", 8, 6.2)
    before = db.scalar(select(func.count()).select_from(TareWeightSetting))
    result = ws.ingest_weighing_transaction(
        db, _payload("STRETCH FILM - M", "500 PRK", 26.0, "P1", "prk-1"),
        source=ws.SOURCE_MACHINE, user_name="test",
    )
    assert result["ok"] is True
    assert result["record"].tare_weight == 6.2
    assert result["record"].net_weight == 19.8
    assert db.scalar(select(func.count()).select_from(TareWeightSetting)) == before
    db.close()


def test_machine_grade_uses_independent_tare():
    db = _session()
    _product(db)
    _tare(db, "500", 12, 8.0)  # Hand Grade must not be used for Machine
    _tare(db, "500 MACHINE", 12, 1.2, grade_type="MACHINE", category="REGULAR")
    raw = _payload("STRETCH FILM - XL", "500", 20.0, "MG1", "mg-1", grade="mg", core=12)
    result = ws.ingest_weighing_transaction(
        db, raw, source=ws.SOURCE_MACHINE, user_name="test")
    assert result["ok"] is True
    assert result["record"].grade_type == "MACHINE"
    assert result["record"].tare_weight == 1.2
    assert result["record"].net_weight == 18.8
    db.close()


def test_manual_tare_record_only_and_save_for_future():
    db = _session()
    product = _product(db)
    rec = ProductionRecord(
        box_number="M1", product_id=product.id, product_name="STRETCH FILM - L",
        machine_plu_name="STRETCH FILM - L", size="700 Maxion", core_size_mm=10,
        grade="hg", grade_type="HAND", category="MAXION", film_width_mm=700,
        production_date=date(2026, 12, 5), gross_weight=20.0,
        inventory_sync_status=ws.SYNC_PENDING,
    )
    db.add(rec)
    db.flush()
    ws.apply_manual_tare(
        db, rec, tare_weight=3.0, save_for_future=False, notes="one-off", user_name="tester"
    )
    assert rec.tare_weight == 3.0
    assert rec.net_weight == 17.0
    assert rec.tare_source == "MANUAL"
    assert db.scalar(select(func.count()).select_from(TareWeightSetting)) == 0

    rec2 = ProductionRecord(
        box_number="M2", product_id=product.id, product_name="STRETCH FILM - L",
        machine_plu_name="STRETCH FILM - L", size="700 Maxion", core_size_mm=10,
        grade="hg", grade_type="HAND", category="MAXION", film_width_mm=700,
        production_date=date(2026, 12, 5), gross_weight=21.0,
        inventory_sync_status=ws.SYNC_PENDING,
    )
    db.add(rec2)
    db.flush()
    ws.apply_manual_tare(
        db, rec2, tare_weight=3.0, save_for_future=True, notes="saved", user_name="tester"
    )
    assert rec2.tare_weight == 3.0
    assert rec2.net_weight == 18.0
    assert rec2.tare_source == "MANUAL_SAVED"
    assert db.scalar(select(func.count()).select_from(TareWeightSetting)) == 1
    saved = db.scalars(select(TareWeightSetting)).one()
    assert saved.grade_type == "HAND"
    assert saved.category == "MAXION"
    assert saved.film_width_mm == 700
    assert saved.core_size_mm == 10
    db.close()


def test_manual_tare_rejects_zero_and_negative_net():
    db = _session()
    product = _product(db)
    rec = ProductionRecord(
        box_number="N1", product_id=product.id, product_name="STRETCH FILM - S",
        machine_plu_name="STRETCH FILM - S", size="500", core_size_mm=6,
        grade="hg", grade_type="HAND", category="REGULAR", film_width_mm=500,
        production_date=date(2026, 12, 5), gross_weight=2.0,
        inventory_sync_status=ws.SYNC_PENDING,
    )
    db.add(rec)
    db.flush()
    try:
        ws.apply_manual_tare(db, rec, tare_weight=0, save_for_future=False, notes="", user_name="tester")
        raise AssertionError("zero tare should fail")
    except ValueError:
        pass
    try:
        ws.apply_manual_tare(db, rec, tare_weight=3.0, save_for_future=False, notes="", user_name="tester")
        raise AssertionError("negative net should fail")
    except ValueError:
        pass
    assert rec.tare_weight is None and rec.net_weight is None
    db.close()


def test_historical_dry_run_scope_and_manual_review():
    db = _session()
    product = _product(db)
    _tare(db, "500", 12, 8.0)
    # Eligible record (id 1) and two manual-review records with forced IDs 87 and 126.
    def _rec(record_id, gross, box, uid):
        r = ProductionRecord(
            id=record_id, box_number=box, product_id=product.id,
            product_name="STRETCH FILM - XL", machine_plu_name="STRETCH FILM - XL",
            size="500 PRK", core_size_mm=12, grade="hg", grade_type="HAND",
            category="PRINTING", film_width_mm=500, production_date=date(2026, 12, 5),
            gross_weight=gross, inventory_sync_status=ws.SYNC_PENDING,
        )
        db.add(r)
        db.flush()
        txn = WeighingTransaction(
            transaction_uid=uid, machine_id="office-pc-bs44", source=ws.SOURCE_MACHINE,
            box_number=box, raw_payload=json.dumps({
                "product": "STRETCH FILM - XL", "size": "500 PRK", "grade": "hg",
                "gross_weight": gross, "box_number": box, "production_date": "2026-12-05",
            }), status=ws.TXN_PROCESSED,
        )
        db.add(txn)
        db.flush()
        r.machine_transaction_id = txn.id
        txn.production_record_id = r.id
        db.commit()
        return r

    eligible = _rec(1, 30.0, "1", "hist-ok")
    _rec(87, 0.065, "87", "hist-neg-1")
    _rec(126, 0.875, "126", "hist-neg-2")
    scope = {"eligible_ids": [1], "manual_review_ids": [87, 126]}
    preview = ws.recalculate_tare_missing(db, dry_run=True, scope=scope)
    assert preview["eligible_ids"] == [1]
    assert preview["eligible_count"] == 1
    assert set(preview["manual_review_ids"]) == {87, 126}
    assert all(r["reason"] != "eligible" for r in preview["rows"] if r["record_id"] in (87, 126))
    assert preview["rows"][0]["expected_net"] == 22.0
    # No production data was changed by dry-run.
    assert eligible.tare_weight is None
    db.close()


def test_failed_retry_reuses_original_uid_and_posts_once():
    db = _session()
    product = _product(db)
    _tare(db, "250", 6, 4.0)
    txn = _failed_txn(
        db, "failed-1", product="STRETCH FILM - S", size="250",
        core=6, gross=31.645, grade="hg", box="1",
    )
    uid = txn.transaction_uid
    before_txns = db.scalar(select(func.count()).select_from(WeighingTransaction))
    preview = ws.retry_failed_transaction(db, txn.id, dry_run=True)
    assert preview["eligible"] is True
    assert preview["row"]["reuses_original_uid"] is True
    assert db.scalar(select(func.count()).select_from(WeighingTransaction)) == before_txns
    assert txn.status == ws.TXN_FAILED

    result = ws.retry_failed_transaction(db, txn.id, dry_run=False)
    assert result["eligible"] is True
    assert result["row"]["status"] == ws.TXN_PROCESSED
    assert db.get(WeighingTransaction, txn.id).transaction_uid == uid
    assert db.scalar(select(func.count()).select_from(WeighingTransaction)) == before_txns
    rec = db.get(ProductionRecord, txn.production_record_id)
    assert rec.product_id == product.id
    assert rec.tare_weight == 4.0
    assert rec.net_weight == 27.645
    assert rec.machine_plu_name == "STRETCH FILM - S"
    assert db.scalar(select(func.count()).select_from(StockMovement).where(
        StockMovement.ref_type == ws.REF_TYPE, StockMovement.ref_id == rec.id
    )) == 1
    # Re-running is safe: the now-PROCESSED transaction is rejected, no new
    # transaction is created and no second stock movement is posted.
    try:
        ws.retry_failed_transaction(db, txn.id, dry_run=False)
        raise AssertionError("re-retry of a PROCESSED transaction should be rejected")
    except ValueError:
        pass
    assert db.scalar(select(func.count()).select_from(WeighingTransaction)) == before_txns
    assert db.scalar(select(func.count()).select_from(StockMovement).where(
        StockMovement.ref_type == ws.REF_TYPE, StockMovement.ref_id == rec.id
    )) == 1
    db.close()


def test_failed_retry_batch_scope_preview():
    db = _session()
    _product(db)
    _tare(db, "250", 6, 4.0)
    t1 = _failed_txn(db, "fail-a", product="STRETCH FILM - S", size="250", core=6, gross=31.0, grade="hg", box="1")
    t2 = _failed_txn(db, "fail-b", product="STRETCH FILM - S", size="250", core=6, gross=32.0, grade="hg", box="2")
    scope = {"potentially_retryable_ids": [t1.id], "manual_review_ids": [t2.id]}
    result = ws.retry_failed_transactions(db, dry_run=True, scope=scope)
    assert result["eligible_count"] == 1
    assert result["manual_review_ids"] == [t2.id]
    assert t1.status == ws.TXN_FAILED
    db.close()


def test_edit_reverses_and_reposts_once_then_delete_reverses():
    db = _session()
    product = _product(db)
    _tare(db, "500", 8, 6.2)
    result = ws.ingest_weighing_transaction(
        db, _payload("STRETCH FILM - M", "500", 26.0, "E1", "edit-1"),
        source=ws.SOURCE_MACHINE, user_name="test",
    )
    rec = result["record"]
    assert db.scalar(select(func.count()).select_from(StockMovement).where(
        StockMovement.ref_type == ws.REF_TYPE, StockMovement.ref_id == rec.id
    )) == 1
    assert rec.tare_weight_setting_id is not None
    ws.edit_production_record(db, rec, {"gross_weight": 30.0}, "tester")
    assert rec.net_weight == 23.8
    assert db.scalar(select(func.count()).select_from(StockMovement).where(
        StockMovement.ref_type == ws.REF_TYPE, StockMovement.ref_id == rec.id
    )) == 1
    # A manual tare edit recomputes net, clears the stale setting FK, and still
    # leaves exactly one stock movement.
    ws.edit_production_record(db, rec, {"tare_weight": 5.0}, "tester")
    assert rec.tare_weight == 5.0
    assert rec.net_weight == 25.0
    assert rec.tare_source == "MANUAL"
    assert rec.tare_weight_setting_id is None
    assert db.scalar(select(func.count()).select_from(StockMovement).where(
        StockMovement.ref_type == ws.REF_TYPE, StockMovement.ref_id == rec.id
    )) == 1
    txn_id = rec.machine_transaction_id
    ws.delete_record_and_reverse_stock(db, rec)
    db.commit()
    assert db.scalar(select(func.count()).select_from(StockMovement).where(
        StockMovement.ref_type == ws.REF_TYPE, StockMovement.ref_id == rec.id
    )) == 0
    assert db.get(WeighingTransaction, txn_id) is not None
    db.close()


def test_grouped_summary_and_serialization_use_new_fields():
    db = _session()
    product = _product(db)
    _tare(db, "500", 8, 6.2)
    ws.ingest_weighing_transaction(
        db, _payload("STRETCH FILM - M", "500 PRK", 26.0, "G1", "group-1"),
        source=ws.SOURCE_MACHINE, user_name="test",
    )
    ws.ingest_weighing_transaction(
        db, _payload("STRETCH FILM - XL", "500", 30.0, "G2", "group-2", core=12),
        source=ws.SOURCE_MACHINE, user_name="test",
    )
    by_cat = ws.grouped_summary(db, "category")
    assert {i["group"] for i in by_cat["items"]} >= {"REGULAR", "PRINTING"}
    by_variant = ws.grouped_summary(db, "variant")
    assert {i["group"] for i in by_variant["items"]} >= {"M", "XL"}
    rows = db.scalars(select(ProductionRecord)).all()
    assert all(_display_product_name(r).startswith("STRETCH FILM -") for r in rows)
    assert all(_serialize_record(r)["product_name"].startswith("STRETCH FILM -") for r in rows)
    db.close()


if __name__ == "__main__":
    test_size_category_normalization()
    test_grade_type_derivation()
    test_regular_and_prk_share_tare()
    test_maxion_sp_and_machine_are_independent()
    test_all_variants_display_exact_sticker_plu_and_core()
    test_prk_ingest_does_not_create_duplicate_setting()
    test_machine_grade_uses_independent_tare()
    test_manual_tare_record_only_and_save_for_future()
    test_manual_tare_rejects_zero_and_negative_net()
    test_historical_dry_run_scope_and_manual_review()
    test_failed_retry_reuses_original_uid_and_posts_once()
    test_failed_retry_batch_scope_preview()
    test_edit_reverses_and_reposts_once_then_delete_reverses()
    test_grouped_summary_and_serialization_use_new_fields()
    print("Stretch Film category/retry/edit tests passed.")
