"""Packaging List: direct barcode-to-Gross-WT weight persistence checks.

Plain asserts (no pytest dependency). Run from the backend directory:

    python tests/test_packaging_scan_weights.py

The camera scanner only produces ordinary `gross_wt` values (e.g. 31.700 -> 31.7)
and relies on the EXISTING create/update API + Default Less / Net WT logic.
No new endpoint, schema, migration or relationship is introduced. These tests
prove decimal weights, repeated identical weights, multiple scans, the
Default Less fallback and Net WT = Gross - Less all survive the final DB save.
"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import PackagingList, PackagingListLine
from app.routers.packaging_lists import (
    _next_list_no, _recalc, _serialize, create_packaging_list,
    get_packaging_list, update_packaging_list,
)
from app.schemas import PackagingListCreate, PackagingListLineIn, PackagingListUpdate


class FakeUser:
    id = 1


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _line(gross, less=None):
    return PackagingListLineIn(gross_wt=gross, less=less)


def test_recalc_decimal_gross_default_less_and_net():
    db = _session()
    pl = PackagingList(
        list_no="PKL-20261205-001", list_date=date(2026, 12, 5),
        customer_name="ACME", item_description="STRETCH FILM",
        less_default=3.2,
    )
    # Three scans: two identical boxes (31.700) + one with less omitted,
    # which must fall back to the list Default Less exactly once.
    _recalc(pl, [
        {"gross_wt": 31.7, "less": 3.2},
        {"gross_wt": 31.7, "less": 3.2},     # different box, identical weight
        {"gross_wt": 29.45, "less": None},   # Default Less fallback
    ])
    db.add(pl)
    db.commit()

    assert len(pl.lines) == 3
    assert [round(ln.gross_wt, 6) for ln in pl.lines] == [31.7, 31.7, 29.45]
    assert [round(ln.less, 6) for ln in pl.lines] == [3.2, 3.2, 3.2]
    assert [round(ln.net_wt, 6) for ln in pl.lines] == [28.5, 28.5, 26.25]
    assert round(pl.total_gross_wt, 6) == 92.85
    assert round(pl.total_less, 6) == 9.6
    assert round(pl.total_net_wt, 6) == 83.25
    db.close()


def test_recalc_no_default_less_and_high_precision_decimals():
    db = _session()
    pl = PackagingList(list_no="PKL-20261205-002", list_date=date(2026, 12, 5),
                       less_default=0)
    _recalc(pl, [
        {"gross_wt": 40.125, "less": 0},
        {"gross_wt": 0.001, "less": None},
    ])
    db.add(pl)
    db.commit()
    assert [round(ln.net_wt, 6) for ln in pl.lines] == [40.125, 0.001]
    assert round(pl.total_net_wt, 6) == 40.126
    db.close()


def test_create_and_get_persist_scanned_lines():
    """End-to-end create -> DB -> serialize, exactly as the Save button does."""
    db = _session()
    data = PackagingListCreate(
        list_date=date(2026, 12, 5),
        customer_name="ACME",
        item_description="STRETCH FILM",
        less_default=3.2,
        lines=[_line(31.7), _line(31.7), _line(29.45), _line(40.125)],
    )
    out = create_packaging_list(data, db, FakeUser(), False)
    assert out["list_no"] == "PKL-20261205-001"
    assert [round(l["gross_wt"], 6) for l in out["lines"]] == [31.7, 31.7, 29.45, 40.125]
    assert [round(l["less"], 6) for l in out["lines"]] == [3.2] * 4
    assert [round(l["net_wt"], 6) for l in out["lines"]] == [28.5, 28.5, 26.25, 36.925]
    assert round(out["total_net_wt"], 6) == 120.175

    again = get_packaging_list(out["id"], db, FakeUser())
    assert [round(l["gross_wt"], 6) for l in again["lines"]] == [31.7, 31.7, 29.45, 40.125]
    persisted = db.scalars(select(PackagingListLine).order_by(PackagingListLine.sr_no)).all()
    assert len(persisted) == 4
    assert [round(ln.sr_no, 0) for ln in persisted] == [1, 2, 3, 4]
    db.close()


def test_update_appends_another_scan_without_changing_header():
    db = _session()
    created = create_packaging_list(PackagingListCreate(
        list_date=date(2026, 12, 5), customer_name="ACME",
        item_description="STRETCH FILM", less_default=3.2,
        lines=[_line(31.7)],
    ), db, FakeUser(), False)

    updated = update_packaging_list(created["id"], PackagingListUpdate(
        lines=[_line(31.7), _line(31.7)],  # a second intentional, identical scan
    ), db, FakeUser(), False)
    assert updated["customer_name"] == "ACME"
    assert updated["item_description"] == "STRETCH FILM"
    assert updated["less_default"] == 3.2
    assert [round(l["gross_wt"], 6) for l in updated["lines"]] == [31.7, 31.7]
    assert round(updated["total_net_wt"], 6) == 57.0
    db.close()


def test_serialize_returns_lines_in_scan_order():
    db = _session()
    pl = PackagingList(list_no="PKL-20261205-003", list_date=date(2026, 12, 5),
                       less_default=1.0)
    for sr in (4, 3, 2, 1):
        pl.lines.append(PackagingListLine(sr_no=sr, gross_wt=31.7,
                                          less=1.0, net_wt=30.7))
    db.add(pl)
    db.commit()
    out = _serialize(pl)
    assert [l["sr_no"] for l in out["lines"]] == [1, 2, 3, 4]
    assert all(round(l["gross_wt"], 6) == 31.7 for l in out["lines"])
    db.close()


def test_next_list_no_unchanged():
    db = _session()
    assert _next_list_no(db, date(2026, 12, 5)) == "PKL-20261205-001"
    db.close()


if __name__ == "__main__":
    test_recalc_decimal_gross_default_less_and_net()
    test_recalc_no_default_less_and_high_precision_decimals()
    test_create_and_get_persist_scanned_lines()
    test_update_appends_another_scan_without_changing_header()
    test_serialize_returns_lines_in_scan_order()
    test_next_list_no_unchanged()
    print("Packaging List scan-weight persistence tests passed.")
