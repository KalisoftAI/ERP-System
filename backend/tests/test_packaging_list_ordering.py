"""Packaging List ordering and list-number date regression checks.

Plain asserts (no pytest dependency). Run from the backend directory:

    python tests/test_packaging_list_ordering.py

Covers:
  * API serialization always returns lines in sr_no ascending order.
  * New list numbers use the operator-selected list_date for both the prefix
    and per-date sequence.
  * The no-date fallback remains today for callers that do not pass a date.
"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import PackagingList, PackagingListLine
from app.routers.packaging_lists import _next_list_no, _serialize


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_serialize_sorts_lines_by_sr_no():
    db = _session()
    pl = PackagingList(
        list_no="PKL-20261201-003", list_date=date(2026, 12, 1),
        customer_name="HITECH", item_description="STRETCH FILM",
    )
    # Deliberately insert the PDF's problematic order: 24..29 then 1..23.
    for sr in list(range(24, 30)) + list(range(1, 24)):
        pl.lines.append(PackagingListLine(sr_no=sr, gross_wt=17.0,
                                         less=1.0, net_wt=16.0))
    db.add(pl)
    db.commit()

    out = _serialize(pl)
    assert [ln["sr_no"] for ln in out["lines"]] == list(range(1, 30))
    db.close()


def test_next_list_no_uses_selected_date_for_prefix_and_sequence():
    db = _session()
    selected = date(2026, 12, 1)
    assert _next_list_no(db, selected) == "PKL-20261201-001"

    db.add(PackagingList(list_no="PKL-20261201-002", list_date=selected))
    db.add(PackagingList(list_no="PKL-20261201-009", list_date=selected))
    # A higher sequence on another date must not affect the selected date.
    db.add(PackagingList(list_no="PKL-20261130-099", list_date=date(2026, 11, 30)))
    db.commit()

    assert _next_list_no(db, selected) == "PKL-20261201-010"
    db.close()


def test_next_list_no_defaults_to_today_when_no_date_is_passed():
    db = _session()
    today = date.today()
    assert _next_list_no(db) == f"PKL-{today:%Y%m%d}-001"
    db.close()


if __name__ == "__main__":
    test_serialize_sorts_lines_by_sr_no()
    test_next_list_no_uses_selected_date_for_prefix_and_sequence()
    test_next_list_no_defaults_to_today_when_no_date_is_passed()
    print("Packaging List ordering/date tests passed.")
