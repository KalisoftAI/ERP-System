"""Smart grade normalization: the exact whitelist, nothing else.

Plain asserts (no pytest). Run from the backend directory:

    python tests/test_grade_normalization.py
"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import ProductionRecord, WeighingTransaction
from app.schemas import WeighingTransactionIn
from app.services import weighing_service as ws
from app.services.grade_normalization import (
    GRADE_HAND, GRADE_MACHINE, GRADE_UNKNOWN, grade_label, is_manual_review,
    normalize_grade,
)


def _session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def test_every_allowed_mapping():
    assert normalize_grade("HG") == GRADE_HAND
    assert normalize_grade("hg") == GRADE_HAND
    assert normalize_grade("h") == GRADE_HAND
    assert normalize_grade("Hand") == GRADE_HAND
    assert normalize_grade("MG") == GRADE_MACHINE
    assert normalize_grade("mg") == GRADE_MACHINE
    assert normalize_grade("Machine") == GRADE_MACHINE


def test_trim_and_case_insensitive():
    assert normalize_grade("  hg  ") == GRADE_HAND
    assert normalize_grade("\tH\n") == GRADE_HAND
    assert normalize_grade("  MaChInE ") == GRADE_MACHINE
    assert normalize_grade("HAND") == GRADE_HAND
    assert normalize_grade("mG") == GRADE_MACHINE


def test_empty_null_unknown_stay_pending():
    assert normalize_grade("") == GRADE_UNKNOWN
    assert normalize_grade(None) == GRADE_UNKNOWN
    assert normalize_grade("   ") == GRADE_UNKNOWN
    assert normalize_grade("Unknown") == GRADE_UNKNOWN
    assert normalize_grade("23") == GRADE_UNKNOWN      # micron in grade field
    assert is_manual_review(GRADE_UNKNOWN) is True
    assert is_manual_review(GRADE_HAND) is False
    assert is_manual_review(GRADE_MACHINE) is False


def test_unlisted_aliases_not_accepted():
    for value in ("Higher", "m/g", "h/g", "machine grade", "hand grade",
                  "MG GRADE", "H.G.", "HAND GRADE", "M", "A", 0):
        assert normalize_grade(value) == GRADE_UNKNOWN, value


def test_labels():
    assert grade_label(GRADE_HAND) == "Hand Grade"
    assert grade_label(GRADE_MACHINE) == "Machine Grade"
    assert "Manual Review" in grade_label(GRADE_UNKNOWN)


def test_ingestion_uses_the_same_normalizer():
    assert ws.derive_grade_type({"grade": "  MG "}) == GRADE_MACHINE
    assert ws.derive_grade_type({"grade": "h"}) == GRADE_HAND
    assert ws.derive_grade_type({"grade": "Higher"}) == GRADE_UNKNOWN
    assert ws.derive_grade_type({}) == GRADE_UNKNOWN
    # Explicit ERP-side classification is not a machine alias.
    assert ws.derive_grade_type({"grade_type": "MACHINE", "grade": "bogus"}) == GRADE_MACHINE


def test_original_grade_is_preserved_for_audit():
    db = _session()
    payload = WeighingTransactionIn(
        product="Test Film", size="400mm", grade="  MG ", box_number="1",
        gross_weight=20.0, production_date=date(2026, 12, 9),
        transaction_id="grade-audit-1",
    )
    result = ws.ingest_weighing_transaction(db, payload, source=ws.SOURCE_MACHINE)
    assert result["ok"]
    rec = result["record"]
    assert rec.grade == "MG"                 # schema trims; original token kept
    assert rec.grade_type == GRADE_MACHINE
    assert '"grade": "MG"' in result["transaction"].raw_payload
    # Unknown grades never silently adopt a Hand Grade tare.
    assert rec.tare_weight is None
    ctx = ws._record_context(db, rec)
    assert ctx["original_grade"] == "MG"
    assert ctx["grade_type"] == GRADE_MACHINE
    db.close()


def test_record_context_always_uses_normalizer():
    db = _session()
    from app.models import Product, ProductCategory
    product = Product(item_code="P1", model="P1", name="P1", uom="KG",
                      category=ProductCategory.finished)
    db.add(product)
    db.flush()
    txn = WeighingTransaction(transaction_uid="ctx-1", source=ws.SOURCE_MACHINE,
                              box_number="1", gross_weight=10.0,
                              raw_payload='{"product": "P1", "size": "500", "grade": " mg ", "gross_weight": 10.0, "box_number": "1"}',
                              status=ws.TXN_PROCESSED)
    db.add(txn)
    db.flush()
    rec = ProductionRecord(
        box_number="1", product_id=product.id, product_name="P1",
        machine_plu_name="P1", size="500", grade=" mg ",
        grade_type="HAND",  # stale legacy value must not override the raw grade
        gross_weight=10.0, inventory_sync_status=ws.SYNC_PENDING,
        machine_transaction_id=txn.id,
    )
    db.add(rec)
    db.flush()
    ctx = ws._record_context(db, rec)
    assert ctx["grade_type"] == GRADE_MACHINE
    assert ctx["original_grade"] == " mg "
    db.close()


if __name__ == "__main__":
    test_every_allowed_mapping()
    test_trim_and_case_insensitive()
    test_empty_null_unknown_stay_pending()
    test_unlisted_aliases_not_accepted()
    test_labels()
    test_ingestion_uses_the_same_normalizer()
    test_original_grade_is_preserved_for_audit()
    test_record_context_always_uses_normalizer()
    print("Grade normalization tests passed.")
