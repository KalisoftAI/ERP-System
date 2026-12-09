"""Regression: adding a Machine/Maxion/SP tare for a size/core that already
has a Hand Grade row must give a clear 409, not an unhandled HTTP 500.

Root cause: the legacy UniqueConstraint ("size", "core_size_mm") predates the
grade_type/category columns. The grade-aware duplicate check allows the new
row, but the INSERT then violates the legacy constraint.

Plain asserts (no pytest). Run from the backend directory:

    python tests/test_tare_setting_legacy_conflict.py
"""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import TareWeightSetting
from app.schemas import TareWeightSettingIn, TareWeightSettingUpdate
from app.routers.production_records import create_tare_setting, update_tare_setting
from app.services import weighing_service as ws

USER = SimpleNamespace(id=1, full_name="test", username="test")


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _hand_500_8(db):
    row = TareWeightSetting(
        size="500", core_size_mm=8, tare_weight=6.2, uom="kg",
        is_active=True, notes="", grade_type="HAND", category="REGULAR",
        film_width_mm=500, created_by="seed", updated_by="seed",
    )
    db.add(row)
    db.commit()
    return row


def test_machine_same_size_text_returns_409_not_500():
    db = _session()
    _hand_500_8(db)

    body = TareWeightSettingIn(
        size="500", core_size_mm=8, tare_weight=1.0, uom="kg",
        grade_type="MACHINE", category="REGULAR", film_width_mm=500,
        is_active=True, notes="",
    )
    try:
        create_tare_setting(body, db, USER)
        assert False, "expected a 409, got success"
    except HTTPException as exc:
        assert exc.status_code == 409, exc.detail
        assert "500 MACHINE" in exc.detail or "distinct Film Size" in exc.detail, exc.detail
    # No partial write left behind
    assert db.scalar(select(func.count()).select_from(TareWeightSetting)) == 1
    db.close()


def test_machine_with_distinct_size_text_is_created_and_resolves():
    db = _session()
    _hand_500_8(db)
    body = TareWeightSettingIn(
        size="500 MACHINE", core_size_mm=8, tare_weight=1.0, uom="kg",
        grade_type="MACHINE", category="REGULAR", film_width_mm=500,
        is_active=True, notes="",
    )
    out = create_tare_setting(body, db, USER)
    assert out["grade_type"] == "MACHINE"
    assert out["tare_weight"] == 1.0
    assert db.scalar(select(func.count()).select_from(TareWeightSetting)) == 2

    # The pending MG / 500 / 8 mm record now resolves to the Machine setting.
    found = ws.find_tare_setting(db, "500", 8, grade_type="MACHINE", category="REGULAR")
    assert found is not None and found.tare_weight == 1.0
    # Hand Grade still uses its own tare.
    hand = ws.find_tare_setting(db, "500", 8, grade_type="HAND", category="REGULAR")
    assert hand is not None and hand.tare_weight == 6.2
    db.close()


def test_same_grade_duplicate_still_rejected():
    db = _session()
    _hand_500_8(db)
    body = TareWeightSettingIn(
        size="500", core_size_mm=8, tare_weight=7.0, uom="kg",
        grade_type="HAND", category="REGULAR", film_width_mm=500,
        is_active=True, notes="",
    )
    try:
        create_tare_setting(body, db, USER)
        assert False, "expected 409"
    except HTTPException as exc:
        assert exc.status_code == 409
    assert db.scalar(select(func.count()).select_from(TareWeightSetting)) == 1
    db.close()


def test_editing_existing_setting_does_not_hit_self_conflict():
    db = _session()
    row = _hand_500_8(db)
    out = update_tare_setting(
        row.id, TareWeightSettingUpdate(tare_weight=6.5), db, USER
    )
    assert out["tare_weight"] == 6.5
    assert db.scalar(select(func.count()).select_from(TareWeightSetting)) == 1
    db.close()


if __name__ == "__main__":
    test_machine_same_size_text_returns_409_not_500()
    test_machine_with_distinct_size_text_is_created_and_resolves()
    test_same_grade_duplicate_still_rejected()
    test_editing_existing_setting_does_not_hit_self_conflict()
    print("Tare-setting legacy-conflict regression tests passed.")
