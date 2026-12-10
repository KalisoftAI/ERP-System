"""Automatic Tare Missing detection / preview / approval regression checks.

Plain asserts (no pytest dependency). Run from the backend directory:

    python tests/test_tare_recalc_preview_approval.py

Covers candidate selection rules, the read-only preview, explicit approval,
inventory idempotency (including repeated approval + Retry Sync), changed
setting/status after preview, and the API/audit integration.
"""
import os
import sys
from datetime import date, datetime, timedelta
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import (
    AuditLog, MovementType, Product, ProductCategory, ProductionRecord,
    StockMovement, TareWeightSetting, WeighingTransaction,
)
from app.routers import production_records as pr
from app.schemas import (
    RecalculationApprovalIn, TareWeightSettingIn, WeighingTransactionIn,
)
from app.services import weighing_service as ws

USER = SimpleNamespace(id=1, full_name="Admin", username="admin")


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _product(db):
    p = Product(item_code="SF-COMMON", model="STRETCH FILM", name="STRETCH FILM",
                uom="KG", category=ProductCategory.finished)
    db.add(p)
    db.flush()
    return p


def _setting(db, *, size="500", core=8, value=1.2, grade_type="HAND",
             category="REGULAR", active=True):
    s = TareWeightSetting(
        size=size, core_size_mm=core, tare_weight=value, uom="kg",
        is_active=active, notes="", grade_type=grade_type, category=category,
        film_width_mm=int(size.split()[0]), created_by="test", updated_by="test",
    )
    db.add(s)
    db.commit()
    return s


def _pending(db, *, uid, grade="hg", size="500", core=8, gross=20.0,
             box="1", remark="Batch No: 081226b"):
    """One real PENDING Tare Missing record from the standard ingestion path."""
    payload = WeighingTransactionIn(
        product="STRETCH FILM - M", size=size, grade=grade, box_number=box,
        gross_weight=gross, production_date=date(2026, 12, 9),
        transaction_id=uid, core_size_mm=core, remark=remark,
    )
    result = ws.ingest_weighing_transaction(db, payload, source=ws.SOURCE_MACHINE)
    assert result["ok"], result["error"]
    rec = result["record"]
    assert rec.tare_weight is None and rec.net_weight is None
    assert rec.inventory_sync_status == ws.SYNC_PENDING
    assert ("No tare weight configured" in rec.inventory_sync_error
            or "Grade type is ambiguous" in rec.inventory_sync_error)
    return rec


def _movement_count(db, rec):
    return db.scalar(
        select(func.count()).select_from(StockMovement).where(
            StockMovement.ref_type == ws.REF_TYPE,
            StockMovement.ref_id == rec.id,
        ))


def _row(preview, record_id):
    return next(r for r in preview["rows"] if r["record_id"] == record_id)


# ---------------------------------------------------------------------------
# A. Tare matching / candidate selection
# ---------------------------------------------------------------------------
def test_correct_product_size_core_grade_category_is_eligible():
    db = _session()
    _product(db)
    rec = _pending(db, uid="match-1")
    s = _setting(db)
    p = ws.find_recalc_candidates(db, setting_id=s.id)
    assert p["read_only"] is True and p["total_checked"] == 1
    assert p["eligible_ids"] == [rec.id]
    assert p["eligible_count"] == 1 and p["excluded_count"] == 0
    assert p["total_expected_net"] == 18.8
    row = _row(p, rec.id)
    assert row["status_label"] == "Eligible" and row["reason"] == "eligible"
    assert row["original_grade"] == "hg"
    assert row["normalized_grade"] == "Hand Grade"
    assert row["product"] and row["size"] == "500" and row["core"] == 8
    assert row["category"] == "REGULAR"
    assert row["proposed_tare"] == 1.2 and row["expected_net_weight"] == 18.8
    assert row["tare_setting_id"] == s.id
    assert row["batch_number"] == "Batch No: 081226b"
    assert row["raw_payload"] and '"grade": "hg"' in row["raw_payload"]
    db.close()


def test_incorrect_size_core_grade_and_inactive_setting_are_excluded():
    db = _session()
    _product(db)
    ok = _pending(db, uid="k-ok", box="1")
    wrong_size = _pending(db, uid="k-size", size="300", box="2")
    wrong_core = _pending(db, uid="k-core", core=12, box="3")
    machine = _pending(db, uid="k-mg", grade="mg", box="4")
    s = _setting(db)
    p = ws.find_recalc_candidates(db, setting_id=s.id)
    assert p["eligible_ids"] == [ok.id]
    for rid in (wrong_size.id, wrong_core.id, machine.id):
        row = _row(p, rid)
        assert row["status_label"] == "Excluded"
        assert "no_active_effective_tare" in row["reason"]

    inactive = _setting(db, size="300", core=8, value=2.0, active=False)
    p2 = ws.find_recalc_candidates(db, setting_id=inactive.id)
    assert p2["note"] == "inactive_setting" and p2["eligible_count"] == 0
    # An inactive setting is never used by the effective matcher.
    assert ws.find_tare_setting(db, "300", 8, grade_type="HAND") is None
    db.close()


def test_ambiguous_grade_is_manual_review():
    db = _session()
    _product(db)
    rec = _pending(db, uid="amb-1", grade="23")
    s = _setting(db)
    p = ws.find_recalc_candidates(db, setting_id=s.id)
    row = _row(p, rec.id)
    assert row["status_label"] == "Manual Review"
    assert "ambiguous_grade_type" in row["reason"]
    assert p["manual_review_count"] == 1 and p["eligible_count"] == 0
    assert p["total_expected_net"] == 0.0
    db.close()


def test_out_of_effective_window_is_excluded():
    db = _session()
    _product(db)
    rec = _pending(db, uid="old-1")
    rec.created_at = datetime.utcnow() - timedelta(days=45)
    db.commit()
    s = _setting(db)
    p = ws.find_recalc_candidates(db, setting_id=s.id)
    assert p["eligible_count"] == 0
    assert "outside_effective_window" in _row(p, rec.id)["reason"]
    db.close()


def test_preview_is_read_only():
    db = _session()
    _product(db)
    rec = _pending(db, uid="ro-1")
    s = _setting(db)
    before_payload = db.get(WeighingTransaction, rec.machine_transaction_id).raw_payload
    before = (rec.tare_weight, rec.net_weight, rec.inventory_sync_status,
              rec.gross_weight, rec.grade, rec.remark)
    ws.find_recalc_candidates(db, setting_id=s.id)
    ws.find_recalc_candidates(db)
    db.refresh(rec)
    after = (rec.tare_weight, rec.net_weight, rec.inventory_sync_status,
             rec.gross_weight, rec.grade, rec.remark)
    assert before == after
    assert db.get(WeighingTransaction, rec.machine_transaction_id).raw_payload == before_payload
    assert _movement_count(db, rec) == 0
    assert db.scalar(select(func.count()).select_from(AuditLog)) == 0
    db.close()


# ---------------------------------------------------------------------------
# B. Recalculation / inventory safety
# ---------------------------------------------------------------------------
def test_approval_posts_inventory_once_and_preserves_machine_data():
    db = _session()
    _product(db)
    rec = _pending(db, uid="appr-1")
    s = _setting(db)
    preview = ws.find_recalc_candidates(db, setting_id=s.id)
    raw_before = db.get(WeighingTransaction, rec.machine_transaction_id).raw_payload
    result = ws.approve_recalculation(
        db, record_ids=[rec.id], setting_id=s.id, user_name="Admin",
        preview_revision=preview["setting_revision"],
    )
    assert result["total_processed"] == 1 and result["success_count"] == 1
    assert result["failed_count"] == 0 and result["skipped_count"] == 0
    row = result["rows"][0]
    assert row["result"] == "SUCCESS"
    assert row["tare_weight"] == 1.2 and row["net_weight"] == 18.8
    assert row["inventory_sync_status"] == ws.SYNC_SYNCED
    db.refresh(rec)
    assert rec.tare_weight == 1.2 and rec.net_weight == 18.8
    assert rec.gross_weight == 20.0
    assert rec.tare_weight_setting_id == s.id and rec.tare_source == "SETTING"
    assert rec.inventory_sync_status == ws.SYNC_SYNCED
    assert db.get(WeighingTransaction, rec.machine_transaction_id).raw_payload == raw_before
    assert rec.grade == "hg" and rec.remark == "Batch No: 081226b"
    assert _movement_count(db, rec) == 1
    movement = db.scalar(select(StockMovement).where(
        StockMovement.ref_type == ws.REF_TYPE, StockMovement.ref_id == rec.id))
    assert movement.quantity == 18.8 and movement.movement_type == MovementType.production_output

    # Retry Sync must not double-post.
    ws.reprocess_record(db, db.get(ProductionRecord, rec.id))
    assert _movement_count(db, rec) == 1
    # Repeated approval must not double-post.
    again = ws.approve_recalculation(db, record_ids=[rec.id], setting_id=s.id,
                                     user_name="Admin")
    assert again["success_count"] == 0 and again["skipped_count"] == 1
    assert again["rows"][0]["reason"] == "not_eligible_in_current_preview"
    assert _movement_count(db, rec) == 1
    # The original preview itself never changed any row.
    assert preview["eligible_count"] == 1
    db.close()


def test_zero_and_negative_net_are_excluded():
    db = _session()
    _product(db)
    negative = _pending(db, uid="neg-1", gross=1.0, box="1")
    zero = _pending(db, uid="zero-1", gross=20.0, box="2")
    _setting(db, value=20.0)   # negative for box 1, exactly zero for box 2
    p = ws.find_recalc_candidates(db, setting_id=_setting_id(db))
    assert p["eligible_count"] == 0
    assert "zero_or_negative_net" in _row(p, negative.id)["reason"]
    assert "zero_or_negative_net" in _row(p, zero.id)["reason"]
    r = ws.approve_recalculation(db, record_ids=[negative.id, zero.id],
                                 setting_id=_setting_id(db), user_name="Admin")
    assert r["success_count"] == 0 and r["skipped_count"] == 2
    assert _movement_count(db, negative) == 0 and _movement_count(db, zero) == 0
    db.close()


def _setting_id(db):
    return db.scalar(select(TareWeightSetting.id).order_by(TareWeightSetting.id))


def test_already_synced_tared_and_existing_movement_are_excluded():
    db = _session()
    _product(db)
    rec = _pending(db, uid="guard-1")
    s = _setting(db)
    # A stock movement already exists for this PENDING record.
    db.add(StockMovement(
        product_id=rec.product_id, movement_type=MovementType.production_output,
        quantity=18.8, transaction_date=date(2026, 12, 9),
        ref_type=ws.REF_TYPE, ref_id=rec.id, remarks="pre-existing",
    ))
    db.commit()
    p = ws.find_recalc_candidates(db, setting_id=s.id)
    assert p["eligible_count"] == 0
    assert "inventory_movement_exists" in _row(p, rec.id)["reason"]
    assert ws.approve_recalculation(db, record_ids=[rec.id], setting_id=s.id,
                                    user_name="Admin")["success_count"] == 0

    # A record with an applied tare is never in the candidate set.
    rec.tare_weight = 1.2
    rec.net_weight = 18.8
    rec.inventory_sync_status = ws.SYNC_SYNCED
    db.commit()
    assert rec.id not in [r["record_id"] for r in
                          ws.find_recalc_candidates(db, setting_id=s.id)["rows"]]
    db.close()


def test_setting_changed_after_preview_is_rejected():
    db = _session()
    _product(db)
    rec = _pending(db, uid="rev-1")
    s = _setting(db)
    preview = ws.find_recalc_candidates(db, setting_id=s.id)
    s.tare_weight = 9.9
    s.updated_at = datetime.utcnow() + timedelta(seconds=2)
    db.commit()
    result = ws.approve_recalculation(
        db, record_ids=[rec.id], setting_id=s.id, user_name="Admin",
        preview_revision=preview["setting_revision"],
    )
    assert result["success_count"] == 0 and result["skipped_count"] == 1
    assert result["rows"][0]["reason"] == "setting_changed_after_preview"
    assert rec.tare_weight is None and _movement_count(db, rec) == 0

    # A fresh preview + approval of the NEW setting value works.
    fresh = ws.find_recalc_candidates(db, setting_id=s.id)
    assert fresh["setting_revision"] != preview["setting_revision"]
    ok = ws.approve_recalculation(db, record_ids=[rec.id], setting_id=s.id,
                                  user_name="Admin",
                                  preview_revision=fresh["setting_revision"])
    assert ok["success_count"] == 1 and rec.net_weight == 10.1
    assert _movement_count(db, rec) == 1
    db.close()


def test_record_status_changed_after_preview_is_skipped():
    db = _session()
    _product(db)
    rec = _pending(db, uid="stat-1")
    s = _setting(db)
    preview = ws.find_recalc_candidates(db, setting_id=s.id)
    assert preview["eligible_ids"] == [rec.id]
    rec.inventory_sync_status = ws.SYNC_FAILED
    db.commit()
    result = ws.approve_recalculation(db, record_ids=[rec.id], setting_id=s.id,
                                      user_name="Admin",
                                      preview_revision=preview["setting_revision"])
    assert result["success_count"] == 0
    assert result["rows"][0]["reason"] == "not_eligible_in_current_preview"
    assert rec.tare_weight is None and _movement_count(db, rec) == 0
    db.close()


def test_concurrent_approval_processes_record_once():
    """Two approvals for the same record: the loser is skipped, never double."""
    db = _session()
    _product(db)
    rec = _pending(db, uid="conc-1")
    s = _setting(db)
    first = ws.approve_recalculation(db, record_ids=[rec.id, rec.id],
                                     setting_id=s.id, user_name="Admin")
    # Duplicate ids in one request are de-duplicated before any work.
    assert first["total_processed"] == 1 and first["success_count"] == 1
    assert first["skipped_count"] == 0
    second = ws.approve_recalculation(db, record_ids=[rec.id], setting_id=s.id,
                                      user_name="Admin")
    assert second["success_count"] == 0
    assert _movement_count(db, rec) == 1
    db.close()


def test_failed_processing_leaves_no_inventory_and_reports_reason():
    db = _session()
    _product(db)
    rec = _pending(db, uid="fail-1")
    s = _setting(db)
    preview = ws.find_recalc_candidates(db, setting_id=s.id)
    original_apply = ws.apply_movement

    def _boom(*args, **kwargs):
        raise RuntimeError("simulated stock engine failure")

    ws.apply_movement = _boom
    try:
        result = ws.approve_recalculation(
            db, record_ids=[rec.id], setting_id=s.id, user_name="Admin",
            preview_revision=preview["setting_revision"],
        )
    finally:
        ws.apply_movement = original_apply
    assert result["failed_count"] == 1 and result["success_count"] == 0
    assert "simulated stock engine failure" in result["rows"][0]["reason"]
    assert _movement_count(db, rec) == 0
    assert rec.inventory_sync_status == ws.SYNC_FAILED
    assert "simulated stock engine failure" in rec.inventory_sync_error
    assert rec.gross_weight == 20.0
    db.close()


# ---------------------------------------------------------------------------
# C. API / audit integration
# ---------------------------------------------------------------------------
def test_setting_save_reports_pending_count_and_endpoints_work():
    db = _session()
    _product(db)
    rec = _pending(db, uid="api-1")
    body = TareWeightSettingIn(
        size="500", core_size_mm=8, tare_weight=1.2, uom="kg",
        grade_type="HAND", category="REGULAR", film_width_mm=500,
        is_active=True, notes="",
    )
    created = pr.create_tare_setting(body, db, USER)
    assert created["pending_recalc_count"] == 1
    sid = created["id"]

    api_preview = pr.recalculation_preview(db, USER, sid)
    assert api_preview["read_only"] is True
    assert api_preview["eligible_ids"] == [rec.id]
    assert api_preview == pr.tare_setting_pending_preview(sid, db, USER)

    audit_before = db.scalar(select(func.count()).select_from(AuditLog))
    assert rec.tare_weight is None and _movement_count(db, rec) == 0
    assert db.scalar(select(func.count()).select_from(AuditLog)) == audit_before

    approval = pr.approve_recalculation_endpoint(
        RecalculationApprovalIn(record_ids=[rec.id], setting_id=sid,
                                preview_revision=api_preview["setting_revision"]),
        db, USER,
    )
    assert approval["total_processed"] == 1
    assert approval["success_count"] == 1
    assert approval["approved_by"] == "Admin"
    assert "audit_entries" not in approval      # internal only
    assert _movement_count(db, rec) == 1
    # Batch + per-record immutable audit rows with the full traceability.
    logs = db.scalars(select(AuditLog).order_by(AuditLog.id)).all()
    assert len(logs) >= 3
    per_record = [l for l in logs if l.entity_id == rec.id and '"approved_by"' in (l.changes or "")]
    assert len(per_record) == 1
    changes = __import__("json").loads(per_record[0].changes)
    for key in ("original_machine_grade", "normalized_grade", "previous_record_status",
                "applied_tare_weight", "tare_setting_id", "previous_tare_value",
                "new_net_weight", "recalculation_timestamp", "approved_by",
                "processing_result", "failure_reason"):
        assert key in changes, key
    assert changes["original_machine_grade"] == "hg"
    assert changes["normalized_grade"] == "Hand Grade"
    assert changes["processing_result"] == "SUCCESS"
    assert changes["applied_tare_weight"] == 1.2
    assert changes["new_net_weight"] == 18.8
    db.close()


def test_retry_sync_path_still_uses_normalizer():
    db = _session()
    _product(db)
    rec = _pending(db, uid="retry-1", grade="mg")
    s = _setting(db, grade_type="MACHINE")
    assert ws.find_tare_setting(db, "500", 8, grade_type="MACHINE") is not None
    ws.reprocess_record(db, db.get(ProductionRecord, rec.id))
    assert rec.tare_weight == 1.2 and rec.net_weight == 18.8
    assert rec.inventory_sync_status == ws.SYNC_SYNCED
    assert _movement_count(db, rec) == 1
    db.close()


if __name__ == "__main__":
    test_correct_product_size_core_grade_category_is_eligible()
    test_incorrect_size_core_grade_and_inactive_setting_are_excluded()
    test_ambiguous_grade_is_manual_review()
    test_out_of_effective_window_is_excluded()
    test_preview_is_read_only()
    test_approval_posts_inventory_once_and_preserves_machine_data()
    test_zero_and_negative_net_are_excluded()
    test_already_synced_tared_and_existing_movement_are_excluded()
    test_setting_changed_after_preview_is_rejected()
    test_record_status_changed_after_preview_is_skipped()
    test_concurrent_approval_processes_record_once()
    test_failed_processing_leaves_no_inventory_and_reports_reason()
    test_setting_save_reports_pending_count_and_endpoints_work()
    test_retry_sync_path_still_uses_normalizer()
    print("Tare recalculation preview/approval tests passed.")
