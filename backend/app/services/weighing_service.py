"""Box-wise production records from weighing transactions (packing-slip data).

This is the Production-side business logic for the weighing machine workflow.
It is deliberately decoupled from any machine communication (that lives in
`services/machine_integration.py`): a transaction can arrive from the machine
API, the clearly-labelled simulation mode, or a manual entry form — all three
funnel through the same `ingest_weighing_transaction` pipeline:

    validate -> dedupe (transaction uid / barcode)
    -> tare lookup (Film Size + Core Size) -> Net = Gross - Tare
    -> save ProductionRecord -> post Inventory (net only)

Safety rules:
  * A duplicate transaction NEVER creates a second record or a second stock
    movement (uid unique index + barcode unique index + ref_type/ref_id guard).
  * The applied tare weight is stored on the record, so later Tare Weight
    Setting changes never alter historical Net Weights.
  * A missing tare configuration never silently passes: the record is saved
    with net_weight NULL, inventory_sync_status PENDING and a clear error;
    `reprocess_record` completes it after the setting is configured.
  * Stock posting uses the shared inventory engine (`apply_movement`) with
    ref_type='production_record', fully separate from the existing
    ProductionOrder / ProductionMovement (ref_type='production_order') flow.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from pydantic import ValidationError

from ..models import (
    MovementType, Product, ProductCategory, ProductSourceType,
    ProductionRecord, StockMovement, TareWeightSetting, WeighingTransaction,
)
from ..schemas import WeighingTransactionIn
from .grade_normalization import (
    GRADE_HAND, GRADE_MACHINE, GRADE_UNKNOWN, grade_label, normalize_grade,
)
from .product_core_mapping import (
    derive_core_size_mm, find_existing_product, is_stretch_film,
)
from .stock_service import apply_movement, reverse_and_remove_ref

# WeighingTransaction.status
TXN_RECEIVED = "RECEIVED"
TXN_PROCESSED = "PROCESSED"
TXN_DUPLICATE = "DUPLICATE"
TXN_FAILED = "FAILED"

# ProductionRecord.inventory_sync_status
SYNC_PENDING = "PENDING"
SYNC_SYNCED = "SYNCED"
SYNC_FAILED = "FAILED"

# StockMovement ref_type used by this module (never collides with the
# ProductionOrder flow which uses ref_type='production_order').
REF_TYPE = "production_record"

# WeighingTransaction.source
SOURCE_MACHINE = "MACHINE_API"
SOURCE_SIMULATION = "SIMULATION"
SOURCE_MANUAL = "MANUAL"

# WeighingTransaction.weighed_at_source — provenance of the exact instant.
WEIGH_SOURCE_MACHINE = "MACHINE_TSPL"
WEIGH_SOURCE_BRIDGE = "BRIDGE_RECEIVED"
WEIGH_SOURCE_PAYLOAD = "PAYLOAD"
WEIGH_SOURCE_ERP = "ERP_RECEIVED"


class DuplicateTransactionError(Exception):
    """Same machine transaction / same barcode delivered more than once."""


class BoxConflictError(ValueError):
    """Same product + size + date + box number already recorded — a genuine
    data conflict that needs review (box counters reset per production run)."""


# ---------------------------------------------------------------------------
# Tare weight settings
# ---------------------------------------------------------------------------
def normalize_size(size: str | None) -> str:
    """Fully space/case-insensitive comparison key (' 400 MM ' -> '400mm'),
    matching the raw-material `squash_key` convention."""
    return "".join((size or "").split()).lower()


# GRADE_HAND / GRADE_MACHINE / GRADE_UNKNOWN are re-exported from the single
# centralized normalizer (services/grade_normalization.py). No other module may
# define its own machine-grade alias table.

CATEGORY_REGULAR = "REGULAR"
CATEGORY_PRINTING = "PRINTING"
CATEGORY_MAXION = "MAXION"
CATEGORY_SP = "SP"

_SIZE_WIDTH_RE = re.compile(r"^\s*(\d+)")
_SIZE_CATEGORY_RE = re.compile(r"(MAXION|SP|PRK)", re.I)


def parse_sticker_size(size: str | None) -> tuple[int | None, str, str]:
    """Return (film_width_mm, category, preserved_original_size).

    ``500 PRK`` -> ``(500, PRINTING, "500 PRK")``. The original text is kept for
    display/audit; only the numeric width and normalized category are used for
    tare lookup. PRK is a printing variant of Regular Hand Grade, not a new
    numeric width.
    """
    original = " ".join((size or "").split()).strip()
    key = re.sub(r"[^A-Z0-9]", "", original.upper())
    width_match = _SIZE_WIDTH_RE.match(original)
    width = int(width_match.group(1)) if width_match else None
    # "MAXION" is the documented category; "MAXON" is kept as a spelling
    # alias. Punctuation (Maxion, Max-ion, M.A.X.I.O.N.) is stripped by `key`.
    if "MAXION" in key or "MAXON" in key:
        category = CATEGORY_MAXION
    elif key.endswith("SP") or "SIDDHART" in key:
        category = CATEGORY_SP
    elif "PRK" in key:  # PRK / P.R.K. / PRK. all normalize to PRINTING
        category = CATEGORY_PRINTING
    else:
        category = CATEGORY_REGULAR
    return width, category, original


def effective_tare_category(category: str | None) -> str:
    """Map Printing to Regular for tare lookup. Maxion/SP stay independent.

    Never silently map Maxion/SP/Machine to Regular.
    """
    category = (category or CATEGORY_REGULAR).upper()
    return CATEGORY_REGULAR if category == CATEGORY_PRINTING else category


def derive_grade_type(raw: dict[str, Any] | Any) -> str:
    """Resolve HAND/MACHINE/UNKNOWN using the centralized normalizer.

    The machine-provided ``grade`` value is the ONLY alias source; no product
    text heuristics and no assumed Hand Grade for a missing/unknown grade.
    An explicit ERP-side ``grade_type`` (HAND/MACHINE/UNKNOWN) still wins for
    callers that already classified the row - it is an ERP field, not a machine
    alias.
    """
    if not isinstance(raw, dict):
        raw = getattr(raw, "model_dump", lambda: {})()
        raw = raw if isinstance(raw, dict) else {}
    explicit = str(raw.get("grade_type") or "").strip().upper()
    if explicit in {GRADE_HAND, GRADE_MACHINE, GRADE_UNKNOWN}:
        return explicit
    return normalize_grade(raw.get("grade"))


def load_verified_historical_scope() -> dict[str, Any]:
    """Load the Phase 1 verified 107-ID scope. Revalidation still happens per row.

    This file is a reviewed audit artifact, not a hidden production update.
    """
    path = Path(__file__).with_name("verified_historical_scope.json")
    return json.loads(path.read_text(encoding="utf-8"))


def load_verified_failed_scope() -> dict[str, Any]:
    """Load the Phase 1 verified failed-transaction retry scope."""
    path = Path(__file__).with_name("verified_failed_scope.json")
    return json.loads(path.read_text(encoding="utf-8"))


def normalize_core_size(core_size_mm: int | str | None) -> int | None:
    """Normalize an optional core size to an int; blank/None stays None.

    8 mm core tare information is PENDING. A missing core never becomes 0 and
    never resolves to a different core's setting.
    """
    if core_size_mm is None or core_size_mm == "":
        return None
    return int(core_size_mm)


def resolve_weighing_instant(payload) -> tuple[datetime, str]:
    """Return the anchored UTC instant and its provenance.

    A supplied timestamp always wins. Only when the sender did not provide one
    do we fall back to the ERP receive time — explicitly labelled so it can
    never be mistaken for a machine-generated weighing time. The Bridge always
    supplies its first-received instant, so this fallback is never a sync time.
    """
    moment = getattr(payload, "weighed_at", None)
    source = str(getattr(payload, "weighed_at_source", "") or "").strip().upper()
    if moment is not None:
        if moment.tzinfo is not None:
            moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
        return moment, source or WEIGH_SOURCE_PAYLOAD
    # No timestamp means no provenance: never label the ERP receive time as
    # machine- or Bridge-generated just because the sender supplied a source.
    return datetime.utcnow(), WEIGH_SOURCE_ERP


def _sync_transaction_weights(db: Session, record: ProductionRecord) -> None:
    """Keep the inbox snapshot aligned with the authoritative record weights."""
    if not record.machine_transaction_id:
        return
    txn = db.get(WeighingTransaction, record.machine_transaction_id)
    if txn is None:
        return
    txn.tare_weight = record.tare_weight
    txn.net_weight = record.net_weight


def _setting_width(row: TareWeightSetting) -> int | None:
    """Effective numeric width for a setting, with legacy NULL fallback."""
    if row.film_width_mm is not None:
        return row.film_width_mm
    return parse_sticker_size(row.size)[0]


def _matches_keys(
    row: TareWeightSetting,
    size: str,
    core_size_mm: int | str | None,
    *,
    grade_type: str = GRADE_HAND,
    category: str | None = None,
) -> bool:
    """Exact effective match for grade/category/width/core.

    A supplied core must match that core ONLY; there is no fallback to another
    core or legacy NULL-core row. UNKNOWN grade never matches. PRINTING maps to
    REGULAR for lookup, so duplicate PRK settings are neither needed nor used.
    Maxion/SP/Machine remain independent.
    """
    grade_type = (grade_type or GRADE_HAND).upper()
    if grade_type == GRADE_UNKNOWN:
        return False
    width, detected_category, _ = parse_sticker_size(size)
    effective_category = effective_tare_category(category or detected_category)
    row_grade = (row.grade_type or GRADE_HAND).upper()
    row_category = (row.category or CATEGORY_REGULAR).upper()
    if row_grade != grade_type:
        return False
    if row_category != effective_category:
        return False
    row_width = _setting_width(row)
    if width is None or row_width is None or row_width != width:
        return False
    core = normalize_core_size(core_size_mm)
    if core is None:
        return row.core_size_mm is None
    return row.core_size_mm == core


def find_tare_setting(
    db: Session,
    size: str,
    core_size_mm: int | str | None = None,
    *,
    grade_type: str = GRADE_HAND,
    category: str | None = None,
) -> TareWeightSetting | None:
    """Active Tare Weight Setting for grade/category/width/core.

    Backwards compatible with the old (size, core) call form: plain numeric
    settings default to HAND / REGULAR and legacy NULL ``film_width_mm`` rows
    still resolve by parsing their stored ``size``.
    """
    if not size or not str(size).strip():
        return None
    rows = db.scalars(
        select(TareWeightSetting).where(TareWeightSetting.is_active == True)  # noqa: E712
    ).all()
    for r in rows:
        if _matches_keys(r, size, core_size_mm, grade_type=grade_type, category=category):
            return r
    return None


def tare_setting_exists(
    db: Session,
    size: str,
    core_size_mm: int | str | None = None,
    exclude_id: int | None = None,
    *,
    grade_type: str = GRADE_HAND,
    category: str | None = None,
) -> bool:
    """Duplicate check for the same effective grade/category/width/core setting."""
    stmt = select(TareWeightSetting).where(TareWeightSetting.is_active == True)  # noqa: E712
    if exclude_id is not None:
        stmt = stmt.where(TareWeightSetting.id != exclude_id)
    rows = db.scalars(stmt).all()
    return any(
        _matches_keys(r, size, core_size_mm, grade_type=grade_type, category=category)
        for r in rows
    )


# ---------------------------------------------------------------------------
# Product resolution (weighing context — finished goods, stock kept in KG)
# ---------------------------------------------------------------------------
def resolve_weighing_product(
    db: Session, product_id: int | None, product_name: str, item_code: str = "", barcode: str = ""
) -> Product | None:
    """Match the machine-entered product to the master, creating it lazily.

    Existing products are always reused unchanged. New products created here
    are finished goods whose stock is tracked by weight (uom KG).
    """
    if product_id:
        return db.get(Product, product_id)
    bc = (barcode or "").strip()
    if bc:
        try:
            prod_id = db.execute(text("SELECT id FROM products WHERE barcode = :bc LIMIT 1"), {"bc": bc}).scalar()
            if prod_id:
                return db.get(Product, prod_id)
        except Exception:
            pass
    ic = (item_code or "").strip()
    name = " ".join((product_name or "").split()).strip()
    if ic:
        existing = db.scalars(select(Product).where(Product.item_code == ic).limit(1)).first()
        if existing:
            return existing
    if name:
        existing = db.scalars(select(Product).where(Product.model == name).limit(1)).first()
        if existing:
            return existing
        existing = db.scalars(
            select(Product).where(func.lower(Product.model) == name.lower()).limit(1)
        ).first()
        if existing:
            return existing
    if not ic and not name:
        return None
    prod = Product(
        item_code=ic,
        model=name or ic,
        name=name or ic,
        category=ProductCategory.finished,
        source_type=ProductSourceType.manufactured,
        uom="KG",
        is_active=True,
    )
    db.add(prod)
    db.flush()
    return prod


def resolve_product_for_transaction(
    db: Session, product_id: int | None, product_name: str, item_code: str = "", barcode: str = ""
) -> Product | None:
    """Resolve the master product for a weighing transaction.

    Stretch Film labels (S/M/L/XL) MUST reuse an existing item code — the
    four suffixes are core sizes of ONE product, not four products. If no
    master row exists, the transaction fails with a clear configuration error
    instead of silently creating a duplicate product record.

    All other names keep the existing lazy-creation behaviour unchanged.
    """
    if product_id:
        return db.get(Product, product_id)
    bc = (barcode or "").strip()
    if bc:
        try:
            prod_id = db.execute(text("SELECT id FROM products WHERE barcode = :bc LIMIT 1"), {"bc": bc}).scalar()
            if prod_id:
                return db.get(Product, prod_id)
        except Exception:
            pass
    name = " ".join((product_name or "").split()).strip()
    if is_stretch_film(name):
        existing = find_existing_product(db, name, item_code)
        if existing is None:
            raise ValueError(
                f"No existing product master found for '{name}'. Map this printed "
                "name to the common Stretch Film item code in the Product master "
                "before weighing — machine transactions never create duplicate "
                "Stretch Film products."
            )
        return existing
    return resolve_weighing_product(db, product_id, name, item_code, barcode=barcode)


# ---------------------------------------------------------------------------
# Inventory posting (net weight, exactly once, traceable)
# ---------------------------------------------------------------------------
def post_record_to_inventory(db: Session, record: ProductionRecord) -> StockMovement | None:
    """Post the record's NET weight to finished-goods stock (Main Store).

    Exactly-once: an existing stock_movements row with
    (ref_type='production_record', ref_id=record.id) is adopted instead of
    posting again; the database additionally enforces this with a partial
    unique index on PostgreSQL. Returns the movement row (or None when the
    record has no net weight yet).
    """
    if record.net_weight is None:
        return None
    existing = db.scalars(
        select(StockMovement).where(
            StockMovement.ref_type == REF_TYPE, StockMovement.ref_id == record.id
        )
    ).first()
    if existing:
        record.inventory_sync_status = SYNC_SYNCED
        record.inventory_movement_id = existing.id
        record.inventory_sync_error = ""
        return existing
    try:
        movement = apply_movement(
            db, record.product_id, MovementType.production_output, record.net_weight,
            record.production_date, ref_type=REF_TYPE, ref_id=record.id,
            remarks=(f"Box {record.box_number} net {record.net_weight:g} kg "
                     f"(production record #{record.id})"),
        )
    except Exception as exc:  # leave the record intact, flag for retry
        record.inventory_sync_status = SYNC_FAILED
        record.inventory_sync_error = str(exc)[:2000]
        raise
    record.inventory_sync_status = SYNC_SYNCED
    record.inventory_movement_id = movement.id
    record.inventory_sync_error = ""
    return movement


# ---------------------------------------------------------------------------
# Main ingestion pipeline
# ---------------------------------------------------------------------------
def find_box_conflict(
    db: Session,
    *,
    product_id: int,
    production_date,
    box_number: str,
    size: str,
    core_size_mm: int | None = None,
    batch_remark: str = "",
) -> ProductionRecord | None:
    """Return the existing ProductionRecord for the SAME physical box, if any.

    Box counters restart for every production batch/run, and all Stretch Film
    variants (S/M/L/XL) resolve to ONE Product Master row. Therefore
    ``product_id + date + size + box_number`` is NOT a unique box identity: it
    falsely rejects (a) a new batch reusing box numbers on the same day and
    (b) a different core-size variant of the same product on the same day.

    The identity also includes the printed Batch No (stored in ``remark``) and
    the core size. A genuine re-delivery / reprint of one sticker has all of
    these identical, so it is still rejected. Used by both ingestion and the
    retry dry-run so the preview always matches real behaviour.
    """
    batch = (batch_remark or "").strip()
    stmt = select(ProductionRecord).where(
        ProductionRecord.product_id == product_id,
        ProductionRecord.production_date == production_date,
        ProductionRecord.box_number == box_number,
        func.lower(func.replace(ProductionRecord.size, " ", "")) == normalize_size(size),
        func.coalesce(ProductionRecord.remark, "") == batch,
    )
    if core_size_mm is None:
        stmt = stmt.where(ProductionRecord.core_size_mm.is_(None))
    else:
        stmt = stmt.where(ProductionRecord.core_size_mm == core_size_mm)
    return db.scalars(stmt).first()


def _process_transaction(db: Session, txn: WeighingTransaction, payload, user_name: str):
    """Create the ProductionRecord for a validated transaction and post stock.

    Runs inside a savepoint (caller wraps with db.begin_nested) so a failure
    never loses the inbox transaction row.
    """
    product = resolve_product_for_transaction(
        db, payload.product_id, payload.product, payload.item_code, barcode=payload.barcode or ""
    )
    if product is None:
        raise ValueError("Product is required — provide product_id or a product/model name")

    # Original machine PLU and category metadata are the authoritative
    # operator-facing values; Product ID stays the common master. These are
    # resolved BEFORE the box check because they are part of box identity.
    raw = payload.model_dump() if hasattr(payload, "model_dump") else dict(payload)
    sticker_plu = str(raw.get("product") or raw.get("product_name") or "").strip()
    width, category, display_size = parse_sticker_size(raw.get("size") or "")
    grade_type = derive_grade_type(raw)
    core_size_mm = normalize_core_size(raw.get("core_size_mm"))
    if core_size_mm is None:
        # Derive from printed suffix (S/M/L/XL); never guess from film width.
        core_size_mm = derive_core_size_mm(sticker_plu)

    # Unique box safeguard. A box counter restarts per batch/run and all
    # Stretch Film variants share one product master, so batch + core are part
    # of the identity. Genuine re-deliveries are still rejected.
    dup = find_box_conflict(
        db,
        product_id=product.id,
        production_date=payload.production_date,
        box_number=payload.box_number,
        size=payload.size,
        core_size_mm=core_size_mm,
        batch_remark=payload.remark or "",
    )
    if dup:
        raise BoxConflictError(
            f"Box number '{payload.box_number}' is already recorded for "
            f"'{product.model}' size '{payload.size}' on {payload.production_date} "
            f"in batch '{payload.remark or ''}' (production record #{dup.id})"
        )

    # Barcode safeguard (the DB unique index on barcode is the final guard).
    if payload.barcode:
        existing_bc = db.scalars(
            select(ProductionRecord).where(ProductionRecord.barcode == payload.barcode)
        ).first()
        if existing_bc:
            raise DuplicateTransactionError(
                f"Barcode '{payload.barcode}' is already recorded "
                f"(production record #{existing_bc.id})"
            )

    key_label = (
        f"size '{display_size}' / category {category} / grade {grade_type}"
        + (f" / core {core_size_mm:g} mm" if core_size_mm is not None else "")
    )
    tare_setting = find_tare_setting(
        db, display_size, core_size_mm, grade_type=grade_type, category=category
    )
    tare = float(tare_setting.tare_weight) if tare_setting else None
    net = None
    sync_error = ""
    tare_source = ""
    if grade_type == GRADE_UNKNOWN:
        sync_error = (
            f"Grade type is ambiguous for {key_label}. Manual grade/tare review required."
        )
    elif tare is None:
        sync_error = (
            f"No tare weight configured for {key_label}. "
            "Configure it under Tare Weight Settings or use Manual Tare."
        )
    else:
        net = round(float(payload.gross_weight) - tare, 3)
        if net < 0:
            raise ValueError(
                f"Gross weight {payload.gross_weight:g} kg is below the configured tare "
                f"weight {tare:g} kg for {key_label}"
            )
        tare_source = "SETTING"

    record = ProductionRecord(
        box_number=payload.box_number,
        barcode=payload.barcode or None,
        product_id=product.id,
        product_name=product.model or sticker_plu,
        machine_plu_name=sticker_plu,
        size=display_size,
        core_size_mm=core_size_mm,
        grade=payload.grade or "",
        grade_type=grade_type,
        category=category,
        film_width_mm=width,
        micron=payload.micron or "",
        production_date=payload.production_date,
        weighed_at=txn.weighed_at,
        weighed_at_source=txn.weighed_at_source or "",
        gross_weight=float(payload.gross_weight),
        tare_weight=tare,
        tare_weight_setting_id=tare_setting.id if tare_setting else None,
        tare_source=tare_source,
        net_weight=net,
        remark=payload.remark or "",
        machine_transaction_id=txn.id,
        inventory_sync_status=SYNC_PENDING,
        inventory_sync_error=sync_error,
        created_by=user_name,
    )
    db.add(record)
    db.flush()

    if net is not None:
        post_record_to_inventory(db, record)
    return record


def ingest_weighing_transaction(db: Session, payload, *, source: str, user_name: str = "") -> dict[str, Any]:
    """Receive one weighing transaction and drive it to a final state.

    Returns a result dict: {ok, status, duplicate, error, transaction, record}.
    Never raises for business-rule failures — the transaction inbox row is
    always committed with a status (PROCESSED / DUPLICATE / FAILED) so machine
    activity is fully auditable.
    """
    uid = ((payload.transaction_id or "").strip()
           or (payload.barcode or "").strip()
           or f"{source}-{uuid4().hex[:12]}")

    # Anchor 1: explicit transaction id (or barcode used as the uid). A repeat
    # delivery only increments the counter — no new record, no stock effect.
    existing_txn = db.scalars(
        select(WeighingTransaction).where(WeighingTransaction.transaction_uid == uid)
    ).first()
    if existing_txn:
        existing_txn.duplicate_count = (existing_txn.duplicate_count or 0) + 1
        db.commit()
        return {
            "ok": False, "status": TXN_DUPLICATE, "duplicate": True, "conflict": False,
            "error": f"Duplicate transaction '{uid}' (already {existing_txn.status.lower()})",
            "transaction": existing_txn,
            "record": (db.get(ProductionRecord, existing_txn.production_record_id)
                       if existing_txn.production_record_id else None),
        }

    weighed_at, weighed_at_source = resolve_weighing_instant(payload)
    txn = WeighingTransaction(
        transaction_uid=uid,
        machine_id=payload.machine_id or "",
        source=source,
        barcode=payload.barcode or None,
        box_number=payload.box_number,
        production_date=payload.production_date,
        gross_weight=float(payload.gross_weight),
        weighed_at=weighed_at,
        weighed_at_source=weighed_at_source,
        raw_payload=json.dumps(payload.model_dump(), default=str),
        status=TXN_RECEIVED,
    )
    db.add(txn)
    try:
        db.flush()
    except IntegrityError:
        # Same uid inserted concurrently — treat as a duplicate delivery.
        db.rollback()
        winner = db.scalars(
            select(WeighingTransaction).where(WeighingTransaction.transaction_uid == uid)
        ).first()
        return {
            "ok": False, "status": TXN_DUPLICATE, "duplicate": True, "conflict": False,
            "error": f"Duplicate transaction '{uid}'",
            "transaction": winner, "record": None,
        }

    try:
        with db.begin_nested():
            record = _process_transaction(db, txn, payload, user_name)
    except DuplicateTransactionError as exc:
        txn.status = TXN_DUPLICATE
        txn.error_message = str(exc)[:2000]
        txn.processed_at = datetime.utcnow()
        db.commit()
        return {"ok": False, "status": TXN_DUPLICATE, "duplicate": True, "conflict": False,
                "error": str(exc), "transaction": txn, "record": None}
    except BoxConflictError as exc:
        txn.status = TXN_FAILED
        txn.error_message = str(exc)[:2000]
        txn.processed_at = datetime.utcnow()
        db.commit()
        return {"ok": False, "status": TXN_FAILED, "duplicate": False, "conflict": True,
                "error": str(exc), "transaction": txn, "record": None}
    except IntegrityError as exc:
        # Race on the barcode unique index — the barcode already exists.
        msg = str(exc).lower()
        if "barcode" in msg:
            txn.status = TXN_DUPLICATE
            txn.error_message = f"Barcode '{payload.barcode}' is already recorded"
            txn.processed_at = datetime.utcnow()
            db.commit()
            return {"ok": False, "status": TXN_DUPLICATE, "duplicate": True, "conflict": False,
                    "error": txn.error_message, "transaction": txn, "record": None}
        txn.status = TXN_FAILED
        txn.error_message = str(exc)[:2000]
        txn.processed_at = datetime.utcnow()
        db.commit()
        return {"ok": False, "status": TXN_FAILED, "duplicate": False, "conflict": False,
                "error": str(exc), "transaction": txn, "record": None}
    except Exception as exc:
        txn.status = TXN_FAILED
        txn.error_message = str(exc)[:2000]
        txn.processed_at = datetime.utcnow()
        db.commit()
        return {"ok": False, "status": TXN_FAILED, "duplicate": False, "conflict": False,
                "error": str(exc), "transaction": txn, "record": None}

    txn.status = TXN_PROCESSED
    txn.processed_at = datetime.utcnow()
    txn.production_record_id = record.id
    _sync_transaction_weights(db, record)
    db.commit()
    return {"ok": True, "status": TXN_PROCESSED, "duplicate": False, "conflict": False,
            "error": "", "transaction": txn, "record": record}


def _record_context(db: Session, record: ProductionRecord) -> dict[str, Any]:
    """Resolve authoritative sticker/category/grade metadata for a record."""
    raw: dict[str, Any] = {}
    txn = None
    if record.machine_transaction_id:
        txn = db.get(WeighingTransaction, record.machine_transaction_id)
        if txn is not None and txn.raw_payload:
            try:
                parsed = json.loads(txn.raw_payload)
                if isinstance(parsed, dict):
                    raw = parsed
            except (TypeError, ValueError):
                raw = {}
    sticker = str(
        raw.get("product") or raw.get("product_name")
        or record.machine_plu_name or record.product_name or ""
    ).strip()
    size = str(raw.get("size") or record.size or "").strip()
    width, detected_category, display_size = parse_sticker_size(size)
    category = (record.category or detected_category or CATEGORY_REGULAR).upper()
    # Original machine value is preserved verbatim (raw_payload + record.grade);
    # the ERP grade is ALWAYS derived through the centralized normalizer so
    # ingestion, Retry Sync, reprocessing and recalc detection agree.
    original_grade = str(raw.get("grade") or record.grade or "")
    grade_type = normalize_grade(original_grade)
    film_width_mm = record.film_width_mm or width
    core_size_mm = normalize_core_size(record.core_size_mm)
    if core_size_mm is None:
        core_size_mm = normalize_core_size(raw.get("core_size_mm"))
    if core_size_mm is None:
        core_size_mm = derive_core_size_mm(sticker)
    return {
        "raw": raw,
        "transaction": txn,
        "transaction_uid": txn.transaction_uid if txn else None,
        "sticker_plu": sticker,
        "size": display_size,
        "film_width_mm": film_width_mm,
        "category": category,
        "grade_type": grade_type,
        "original_grade": original_grade,
        "core_size_mm": core_size_mm,
    }


def _core_size_for_record(db: Session, record: ProductionRecord) -> int | None:
    """Backwards-compatible core helper used by older callers/tests."""
    return _record_context(db, record)["core_size_mm"]


def reprocess_record(db: Session, record: ProductionRecord) -> ProductionRecord:
    """Complete a PENDING/FAILED record using effective tare rules.

    Historical protection: an already-applied tare is NEVER re-read. Missing
    metadata is backfilled from the original raw payload. Stock posting is
    exactly-once.
    """
    ctx = _record_context(db, record)
    if not record.machine_plu_name:
        record.machine_plu_name = ctx["sticker_plu"]
    if not record.grade_type:
        record.grade_type = ctx["grade_type"]
    if not record.category:
        record.category = ctx["category"]
    if record.film_width_mm is None:
        record.film_width_mm = ctx["film_width_mm"]
    if record.core_size_mm is None:
        record.core_size_mm = ctx["core_size_mm"]
    if not record.tare_source and record.tare_weight is not None:
        record.tare_source = "LEGACY"

    if record.tare_weight is None:
        if ctx["grade_type"] == GRADE_UNKNOWN:
            record.inventory_sync_status = SYNC_PENDING
            record.inventory_sync_error = (
                f"Grade type is ambiguous for size '{ctx['size']}' / category {ctx['category']}. "
                "Manual grade/tare review required."
            )
            _sync_transaction_weights(db, record)
            db.commit()
            return record
        setting = find_tare_setting(
            db, ctx["size"], ctx["core_size_mm"],
            grade_type=ctx["grade_type"], category=ctx["category"],
        )
        if setting is None:
            record.inventory_sync_status = SYNC_PENDING
            record.inventory_sync_error = (
                f"No tare weight configured for size '{ctx['size']}' / "
                f"category {ctx['category']} / grade {ctx['grade_type']} / "
                f"core {ctx['core_size_mm']} mm. Configure it or use Manual Tare."
            )
            _sync_transaction_weights(db, record)
            db.commit()
            return record
        tare = float(setting.tare_weight)
        net = round(float(record.gross_weight or 0) - tare, 3)
        if net < 0:
            record.inventory_sync_status = SYNC_FAILED
            record.inventory_sync_error = (
                f"Gross weight {record.gross_weight:g} kg is below tare {tare:g} kg."
            )
            _sync_transaction_weights(db, record)
            db.commit()
            return record
        record.tare_weight = tare
        record.tare_weight_setting_id = setting.id
        record.tare_source = "SETTING"
        record.net_weight = net
        record.inventory_sync_error = ""

    try:
        post_record_to_inventory(db, record)
    except Exception:
        _sync_transaction_weights(db, record)
        db.commit()
        return record
    _sync_transaction_weights(db, record)
    db.commit()
    return record


def recalculate_tare_missing(
    db: Session, *, dry_run: bool = True, scope: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Safe dry-run/recalculation for verified historical Tare Missing records.

    Revalidates every candidate against current data. Only records in the
    reviewed 107-ID scope, with unambiguous grade/category/tare, positive net,
    no existing stock movement and unique UID are eligible. Records 87/126 are
    excluded by the reviewed manual-review scope.
    """
    scope = scope or load_verified_historical_scope()
    scope_ids = set(int(x) for x in scope.get("eligible_ids", []))
    manual_ids = set(int(x) for x in scope.get("manual_review_ids", []))

    records = db.scalars(
        select(ProductionRecord)
        .where(
            ProductionRecord.net_weight.is_(None),
            ProductionRecord.tare_weight.is_(None),
            ProductionRecord.inventory_sync_status.in_((SYNC_PENDING, SYNC_FAILED)),
        )
        .order_by(ProductionRecord.id)
    ).all()

    uid_counts = dict(db.execute(
        select(WeighingTransaction.transaction_uid, func.count())
        .group_by(WeighingTransaction.transaction_uid)
    ).all())
    movement_counts = dict(db.execute(
        select(StockMovement.ref_id, func.count())
        .where(StockMovement.ref_type == REF_TYPE)
        .group_by(StockMovement.ref_id)
    ).all())

    rows: list[dict[str, Any]] = []
    eligible_ids: list[int] = []
    skipped: list[dict[str, Any]] = []
    for record in records:
        ctx = _record_context(db, record)
        reasons: list[str] = []
        if record.id in manual_ids:
            reasons.append("manual_review_scope")
        if record.id not in scope_ids:
            reasons.append("not_in_verified_scope")
        if record.tare_weight is not None or record.net_weight is not None:
            reasons.append("already_applied")
        if record.inventory_sync_status not in (SYNC_PENDING, SYNC_FAILED):
            reasons.append(f"sync_status={record.inventory_sync_status}")
        if record.inventory_movement_id is not None or movement_counts.get(record.id, 0) > 0:
            reasons.append("stock_movement_exists")
        if not ctx["transaction_uid"]:
            reasons.append("missing_transaction_uid")
        if uid_counts.get(ctx["transaction_uid"], 0) != 1:
            reasons.append("duplicate_transaction_uid")
        txn = ctx["transaction"]
        if txn is not None and txn.production_record_id not in (None, record.id):
            reasons.append("transaction_links_another_record")
        if ctx["grade_type"] == GRADE_UNKNOWN:
            reasons.append("ambiguous_grade_type")
        if ctx["film_width_mm"] is None or ctx["core_size_mm"] is None:
            reasons.append("missing_width_or_core")
        setting = find_tare_setting(
            db, ctx["size"], ctx["core_size_mm"],
            grade_type=ctx["grade_type"], category=ctx["category"],
        )
        proposed_tare = float(setting.tare_weight) if setting else None
        gross = float(record.gross_weight or 0)
        expected_net = round(gross - proposed_tare, 3) if proposed_tare is not None else None
        if setting is None:
            reasons.append("no_active_effective_tare")
        if expected_net is None:
            reasons.append("no_expected_net")
        elif expected_net < 0:
            reasons.append("negative_net")
        row = {
            "record_id": record.id,
            "transaction_id": ctx["transaction_uid"],
            "sticker_plu": ctx["sticker_plu"],
            "category": ctx["category"],
            "grade_type": ctx["grade_type"],
            "size": ctx["size"],
            "film_width_mm": ctx["film_width_mm"],
            "core_size_mm": ctx["core_size_mm"],
            "gross_weight": gross,
            "proposed_tare": proposed_tare,
            "expected_net": expected_net,
            "reason": "; ".join(reasons) if reasons else "eligible",
        }
        rows.append(row)
        if reasons:
            skipped.append({"id": record.id, "reason": row["reason"]})
        else:
            eligible_ids.append(record.id)

    result: dict[str, Any] = {
        "dry_run": dry_run,
        "scope_count": len(scope_ids),
        "manual_review_ids": sorted(manual_ids),
        "eligible_count": len(eligible_ids),
        "eligible_ids": eligible_ids,
        "rows": rows,
        "skipped": skipped,
    }
    if dry_run:
        return result

    updated: list[dict[str, Any]] = []
    for record_id in eligible_ids:
        record = reprocess_record(db, db.get(ProductionRecord, record_id))
        updated.append({
            "id": record.id,
            "size": record.size,
            "category": record.category,
            "grade_type": record.grade_type,
            "core_size_mm": record.core_size_mm,
            "gross_weight": record.gross_weight,
            "tare_weight": record.tare_weight,
            "net_weight": record.net_weight,
            "inventory_sync_status": record.inventory_sync_status,
        })
    result["updated"] = updated
    result["updated_count"] = len(updated)
    return result


# ---------------------------------------------------------------------------
# Automatic Tare Missing detection -> READ-ONLY preview -> approved recalc
# ---------------------------------------------------------------------------
# The existing ``recalculate_tare_missing`` keeps its reviewed 107-ID scope and
# its safeguards UNCHANGED. Everything below is a separate, bounded candidate
# selection for records outside that scope, plus the explicit approval path.
# Both paths reuse ``find_tare_setting`` / ``reprocess_record`` /
# ``post_record_to_inventory`` - there is no second tare or inventory engine.

RECALC_LOOKBACK_DAYS = 30
RECALC_STATUS_ELIGIBLE = "ELIGIBLE"
RECALC_STATUS_REVIEW = "MANUAL_REVIEW"
RECALC_STATUS_EXCLUDED = "EXCLUDED"
RECALC_STATUS_LABELS = {
    RECALC_STATUS_ELIGIBLE: "Eligible",
    RECALC_STATUS_REVIEW: "Manual Review",
    RECALC_STATUS_EXCLUDED: "Excluded",
}


def _recalc_inputs(db: Session, *, trigger_settings: list[TareWeightSetting],
                   anchor: datetime, lookback_days: int) -> dict[str, Any]:
    """Snapshot the read-only facts needed to revalidate every candidate."""
    scope = load_verified_historical_scope()
    uid_counts = dict(db.execute(
        select(WeighingTransaction.transaction_uid, func.count())
        .group_by(WeighingTransaction.transaction_uid)
    ).all())
    movement_counts = dict(db.execute(
        select(StockMovement.ref_id, func.count())
        .where(StockMovement.ref_type == REF_TYPE)
        .group_by(StockMovement.ref_id)
    ).all())
    return {
        "db": db,
        "trigger_ids": {s.id for s in trigger_settings},
        "anchor": anchor,
        "lookback_days": lookback_days,
        "scope_ids": {int(x) for x in scope.get("eligible_ids", [])},
        "manual_ids": {int(x) for x in scope.get("manual_review_ids", [])},
        "uid_counts": uid_counts,
        "movement_counts": movement_counts,
    }


def _evaluate_recalc_candidate(record: ProductionRecord,
                               inputs: dict[str, Any]) -> dict[str, Any]:
    """Classify ONE record as Eligible / Manual Review / Excluded (read-only).

    All matching goes through ``_record_context`` (original machine payload) and
    ``find_tare_setting`` (the existing effective grade/category/width/core
    rules). No weight, status or inventory row is touched here.
    """
    db = inputs["db"]
    ctx = _record_context(db, record)
    original_grade = ctx["original_grade"]
    # Centralized normalizer - identical for ingestion, Retry Sync, reprocessing
    # and this detection path.
    grade_type = normalize_grade(original_grade)
    gross = float(record.gross_weight or 0)
    size, category = ctx["size"], ctx["category"]
    core, width = ctx["core_size_mm"], ctx["film_width_mm"]
    txn, uid = ctx["transaction"], ctx["transaction_uid"]

    setting = None
    if grade_type != GRADE_UNKNOWN:
        setting = find_tare_setting(
            db, size, core, grade_type=grade_type, category=category
        )
    proposed_tare = float(setting.tare_weight) if setting else None
    expected_net = round(gross - proposed_tare, 3) if proposed_tare is not None else None

    reasons: list[str] = []
    if record.inventory_sync_status == SYNC_SYNCED:
        reasons.append("already_synced")
    if record.tare_weight is not None or record.net_weight is not None:
        reasons.append("tare_already_applied")
    if (record.inventory_movement_id is not None
            or inputs["movement_counts"].get(record.id, 0) > 0):
        reasons.append("inventory_movement_exists")
    if gross <= 0:
        reasons.append("invalid_gross_weight")
    if grade_type == GRADE_UNKNOWN:
        reasons.append("ambiguous_grade_type")
    if width is None or core is None:
        reasons.append("missing_width_or_core")
    if setting is None:
        reasons.append("no_active_effective_tare")
    elif setting.id not in inputs["trigger_ids"]:
        reasons.append("not_matching_trigger_setting")
    if expected_net is None:
        reasons.append("no_expected_net")
    elif expected_net <= 0:
        reasons.append("zero_or_negative_net")
    if inputs["uid_counts"].get(uid, 0) != 1:
        reasons.append("duplicate_transaction_uid")
    if txn is not None and txn.production_record_id not in (None, record.id):
        reasons.append("transaction_links_another_record")
    if record.id in inputs["manual_ids"]:
        reasons.append("manual_review_scope")

    in_verified_scope = record.id in inputs["scope_ids"]
    if in_verified_scope:
        # Existing historical safeguards, unchanged.
        if record.inventory_sync_status not in (SYNC_PENDING, SYNC_FAILED):
            reasons.append(f"sync_status={record.inventory_sync_status}")
    else:
        # Separate safe candidate-selection process for records OUTSIDE the
        # reviewed historical scope: never "every historical record".
        # Only recent, machine-originated, auditable Tare Missing rows that
        # resolve to the newly active setting are considered.
        if txn is None or not ctx["raw"]:
            reasons.append("no_original_machine_payload")
        if record.inventory_sync_status != SYNC_PENDING:
            reasons.append("not_tare_missing_pending")
        err = (record.inventory_sync_error or "").lower()
        if err and ("no tare weight configured" not in err
                    and "grade type is ambiguous" not in err):
            reasons.append("pending_for_other_reason")
        created = record.created_at
        lower = inputs["anchor"] - timedelta(days=inputs["lookback_days"])
        if created is None or created > inputs["anchor"] or created < lower:
            reasons.append("outside_effective_window")

    if not reasons:
        status = RECALC_STATUS_ELIGIBLE
    elif "ambiguous_grade_type" in reasons and set(reasons) <= {
        "ambiguous_grade_type", "no_active_effective_tare", "no_expected_net",
        "pending_for_other_reason",
    }:
        status = RECALC_STATUS_REVIEW
    else:
        status = RECALC_STATUS_EXCLUDED

    product_name = (record.machine_plu_name or record.product_name
                    or (record.product.model if record.product else "") or "")
    return {
        "record_id": record.id,
        "batch_number": record.remark or "",
        "box_number": record.box_number,
        "production_date": (record.production_date.isoformat()
                            if record.production_date else None),
        "product": product_name,
        "size": size,
        "core": core,
        "original_grade": original_grade,
        "normalized_grade": grade_label(grade_type),
        "category": category,
        "gross_weight": gross,
        "proposed_tare": proposed_tare,
        "expected_net_weight": expected_net,
        "tare_setting_id": setting.id if setting else None,
        "status": status,
        "status_label": RECALC_STATUS_LABELS[status],
        "reason": "; ".join(reasons) if reasons else "eligible",
        "inventory_sync_status": record.inventory_sync_status,
        "transaction_uid": uid,
        "raw_payload": txn.raw_payload if txn else "",
        # Internal fields for approval-time revalidation / audit fingerprint.
        "_grade_type": grade_type,
        "_previous_status": record.inventory_sync_status,
        "_previous_tare": record.tare_weight,
        "_scope": "verified" if in_verified_scope else "recent",
    }


def _empty_recalc_preview(setting_id: int | None, note: str = "") -> dict[str, Any]:
    return {
        "setting_id": setting_id, "read_only": True, "note": note,
        "setting_revision": None,
        "scope_count": 0, "manual_review_ids": [],
        "total_checked": 0, "eligible_count": 0,
        "manual_review_count": 0, "excluded_count": 0,
        "total_expected_net": 0.0, "eligible_ids": [], "rows": [],
        "effective_from": None, "effective_to": None,
        "out_of_scope_policy": {
            "lookback_days": RECALC_LOOKBACK_DAYS,
            "requires_original_transaction": True,
            "requires_active_matching_setting": True,
            "requires_unique_uid_and_no_movement": True,
        },
    }


def _recalc_trigger(db: Session, setting_id: int | None,
                    lookback_days: int) -> tuple[list[TareWeightSetting], datetime, str]:
    """Resolve the active setting(s) that triggered detection and the anchor."""
    if setting_id is not None:
        setting = db.get(TareWeightSetting, setting_id)
        if setting is None:
            raise ValueError(f"Tare setting {setting_id} not found.")
        if not setting.is_active:
            return [], datetime.utcnow(), "inactive_setting"
        anchor = max(setting.created_at or datetime.utcnow(),
                     setting.updated_at or datetime.utcnow())
        return [setting], anchor, ""
    trigger = db.scalars(
        select(TareWeightSetting).where(TareWeightSetting.is_active == True)  # noqa: E712
    ).all()
    return trigger, datetime.utcnow(), ""


def find_recalc_candidates(
    db: Session, *, setting_id: int | None = None,
    lookback_days: int = RECALC_LOOKBACK_DAYS,
) -> dict[str, Any]:
    """READ-ONLY preview of PENDING Tare Missing records for a setting.

    ``setting_id`` scopes detection to the setting that was just created,
    updated or activated (the notification flow). Without it, all currently
    active settings are considered. Verified historical scope records keep the
    existing safeguards; other records use the separate bounded policy above.
    """
    trigger_settings, anchor, note = _recalc_trigger(db, setting_id, lookback_days)
    if note:
        return _empty_recalc_preview(setting_id, note)

    inputs = _recalc_inputs(db, trigger_settings=trigger_settings,
                            anchor=anchor, lookback_days=lookback_days)
    candidates = db.scalars(
        select(ProductionRecord).where(
            ProductionRecord.tare_weight.is_(None),
            ProductionRecord.net_weight.is_(None),
            ProductionRecord.inventory_sync_status.in_((SYNC_PENDING, SYNC_FAILED)),
        ).order_by(ProductionRecord.id)
    ).all()
    rows = [_evaluate_recalc_candidate(r, inputs) for r in candidates]
    eligible = [r for r in rows if r["status"] == RECALC_STATUS_ELIGIBLE]
    result = _empty_recalc_preview(setting_id)
    result.update({
        "scope_count": len(inputs["scope_ids"]),
        "manual_review_ids": sorted(inputs["manual_ids"]),
        "total_checked": len(rows),
        "eligible_count": len(eligible),
        "manual_review_count": sum(
            1 for r in rows if r["status"] == RECALC_STATUS_REVIEW),
        "excluded_count": sum(
            1 for r in rows if r["status"] == RECALC_STATUS_EXCLUDED),
        "total_expected_net": round(
            sum(float(r["expected_net_weight"] or 0) for r in eligible), 3),
        "eligible_ids": [r["record_id"] for r in eligible],
        "rows": rows,
        "effective_from": (anchor - timedelta(days=lookback_days)).isoformat(),
        "effective_to": anchor.isoformat(),
        # Stateless preview fingerprint: approval must belong to THIS revision
        # of the setting (an edit/activation/deactivation changes updated_at).
        "setting_revision": anchor.isoformat() if setting_id is not None else None,
    })
    return result


def count_recalc_candidates(db: Session, *, setting_id: int) -> int:
    """Lightweight notification count (same read-only selection, no writes)."""
    return find_recalc_candidates(db, setting_id=setting_id)["eligible_count"]


def _lock_record_for_update(db: Session, record: ProductionRecord) -> None:
    """Row-level lock on PostgreSQL so two approvals cannot process one record."""
    if db.get_bind().dialect.name != "postgresql":
        return  # SQLite (tests) has no row locks; revalidation still applies.
    db.refresh(record, with_for_update=True)


def approve_recalculation(
    db: Session, *, record_ids: list[int], setting_id: int | None = None,
    user_name: str = "", preview_revision: str | None = None,
) -> dict[str, Any]:
    """Explicit admin approval: revalidate, then use ``reprocess_record``.

    Exactly-once inventory is guaranteed by the existing workflow:
    ``reprocess_record`` -> ``post_record_to_inventory`` adopts an existing
    (ref_type, ref_id) movement and the PostgreSQL partial unique index
    ``uq_stock_movements_production_record`` is the final guard. A preview is
    recomputed here, so no client-supplied state is trusted.
    """
    requested: list[int] = []
    for rid in record_ids or []:
        rid = int(rid)
        if rid not in requested:
            requested.append(rid)

    preview = find_recalc_candidates(db, setting_id=setting_id)
    revision_mismatch = (
        preview_revision is not None
        and preview["setting_revision"] != preview_revision
    )
    eligible_by_id = {
        r["record_id"]: r for r in preview["rows"]
        if r["status"] == RECALC_STATUS_ELIGIBLE
    }
    if revision_mismatch:
        eligible_by_id = {}   # setting changed after the reviewed preview
    # Fresh read at approval time; never reuse a stale identity-map object.
    db.expire_all()
    inputs = None  # computed lazily below for per-record revalidation
    rows: list[dict[str, Any]] = []
    audit_entries: list[dict[str, Any]] = []

    def _audit(record_id: int, row: dict[str, Any], result: str,
               reason: str = "") -> dict[str, Any]:
        entry = {
            "original_machine_grade": row.get("original_grade", ""),
            "normalized_grade": row.get("normalized_grade", ""),
            "previous_record_status": row.get("_previous_status", ""),
            "applied_tare_weight": row.get("proposed_tare"),
            "tare_setting_id": row.get("tare_setting_id"),
            "previous_tare_value": row.get("_previous_tare"),
            "new_net_weight": row.get("expected_net_weight"),
            "recalculation_timestamp": datetime.utcnow().isoformat() + "Z",
            "approved_by": user_name,
            "processing_result": result,
            "failure_reason": reason,
        }
        audit_entries.append({"record_id": record_id, "audit": entry})
        return entry

    for rid in requested:
        preview_row = eligible_by_id.get(rid)
        if preview_row is None:
            reason = ("setting_changed_after_preview" if revision_mismatch
                      else "not_eligible_in_current_preview")
            rows.append({"record_id": rid, "result": "SKIPPED",
                         "reason": reason, "status_label": "Skipped"})
            _audit(rid, {}, "SKIPPED", reason)
            continue
        record = db.get(ProductionRecord, rid)
        if record is None:
            rows.append({"record_id": rid, "result": "SKIPPED",
                         "reason": "record_not_found", "status_label": "Skipped"})
            _audit(rid, preview_row, "SKIPPED", "record_not_found")
            continue
        try:
            _lock_record_for_update(db, record)
        except Exception:
            db.rollback()
        # Revalidate every condition against the latest DB state, using the
        # SAME trigger/anchor policy as the approved preview.
        if inputs is None:
            trigger, anchor, _ = _recalc_trigger(db, setting_id, RECALC_LOOKBACK_DAYS)
            inputs = _recalc_inputs(db, trigger_settings=trigger,
                                    anchor=anchor,
                                    lookback_days=RECALC_LOOKBACK_DAYS)
        fresh = _evaluate_recalc_candidate(record, inputs)
        if fresh["status"] != RECALC_STATUS_ELIGIBLE:
            rows.append({"record_id": rid, "result": "SKIPPED",
                         "reason": fresh["reason"], "status_label": "Skipped"})
            _audit(rid, preview_row, "SKIPPED", fresh["reason"])
            continue
        # Preview fingerprint: setting/tare/gross/status must not have changed.
        if (fresh["tare_setting_id"] != preview_row["tare_setting_id"]
                or fresh["proposed_tare"] != preview_row["proposed_tare"]
                or fresh["gross_weight"] != preview_row["gross_weight"]
                or fresh["_previous_status"] != preview_row["_previous_status"]):
            rows.append({"record_id": rid, "result": "SKIPPED",
                         "reason": "changed_after_preview",
                         "status_label": "Skipped"})
            _audit(rid, preview_row, "SKIPPED", "changed_after_preview")
            continue
        try:
            updated = reprocess_record(db, record)
        except Exception as exc:
            db.rollback()
            reason = str(exc)[:2000]
            rows.append({"record_id": rid, "result": "FAILED",
                         "reason": reason, "status_label": "Failed"})
            _audit(rid, preview_row, "FAILED", reason)
            continue
        if updated.inventory_sync_status != SYNC_SYNCED:
            reason = updated.inventory_sync_error or "inventory posting did not succeed"
            rows.append({"record_id": rid, "result": "FAILED",
                         "reason": reason, "status_label": "Failed"})
            _audit(rid, preview_row, "FAILED", reason)
            continue
        rows.append({
            "record_id": rid, "result": "SUCCESS", "reason": "",
            "status_label": "Recalculated",
            "tare_weight": updated.tare_weight,
            "tare_setting_id": updated.tare_weight_setting_id,
            "net_weight": updated.net_weight,
            "gross_weight": updated.gross_weight,
            "inventory_sync_status": updated.inventory_sync_status,
            "inventory_movement_id": updated.inventory_movement_id,
        })
        _audit(rid, preview_row, "SUCCESS")

    success = sum(1 for r in rows if r["result"] == "SUCCESS")
    failed = sum(1 for r in rows if r["result"] == "FAILED")
    skipped = sum(1 for r in rows if r["result"] == "SKIPPED")
    return {
        "setting_id": setting_id,
        "total_processed": len(rows),
        "success_count": success,
        "failed_count": failed,
        "skipped_count": skipped,
        "manual_review_required": preview["manual_review_count"],
        "setting_revision": preview["setting_revision"],
        "rows": rows,
        "audit_entries": audit_entries,
        "approved_by": user_name,
    }


def apply_manual_tare(
    db: Session,
    record: ProductionRecord,
    *,
    tare_weight: float,
    save_for_future: bool,
    notes: str,
    user_name: str,
    grade_type: str | None = None,
    category: str | None = None,
    film_width_mm: int | None = None,
    core_size_mm: int | None = None,
) -> ProductionRecord:
    """Apply an operator-supplied tare to one record only, or save it for future."""
    if record.tare_weight is not None or record.net_weight is not None:
        raise ValueError("Record already has an applied tare/net weight.")
    if record.inventory_movement_id is not None or db.scalar(
        select(func.count()).select_from(StockMovement)
        .where(StockMovement.ref_type == REF_TYPE, StockMovement.ref_id == record.id)
    ):
        raise ValueError("Record already has an inventory movement.")
    if tare_weight <= 0:
        raise ValueError("Tare weight must be greater than zero.")
    gross = float(record.gross_weight or 0)
    net = round(gross - tare_weight, 3)
    if net < 0:
        raise ValueError(f"Net weight would be negative ({net:g} kg).")

    ctx = _record_context(db, record)
    effective_grade = (grade_type or ctx["grade_type"] or GRADE_HAND).upper()
    effective_category = (category or ctx["category"] or CATEGORY_REGULAR).upper()
    width = film_width_mm or ctx["film_width_mm"]
    core = core_size_mm or ctx["core_size_mm"]
    if effective_grade == GRADE_UNKNOWN:
        raise ValueError("Ambiguous grade type; resolve grade before manual tare.")
    if width is None or core is None:
        raise ValueError("Film width and core size are required for manual tare.")
    if save_for_future and effective_category == CATEGORY_PRINTING:
        raise ValueError(
            "Printing (PRK) uses the Regular Hand Grade setting; do not create "
            "a duplicate PRK tare setting."
        )

    setting_id = None
    tare_source = "MANUAL"
    if save_for_future:
        if tare_setting_exists(
            db, record.size, core,
            grade_type=effective_grade, category=effective_category,
        ):
            raise ValueError(
                "An active tare setting already exists for this grade/category/"
                "width/core combination."
            )
        setting = TareWeightSetting(
            size=record.size,
            core_size_mm=core,
            tare_weight=tare_weight,
            uom="kg",
            is_active=True,
            notes=notes or "Manual tare saved from production record",
            grade_type=effective_grade,
            category=effective_category,
            film_width_mm=width,
            created_by=user_name,
            updated_by=user_name,
        )
        db.add(setting)
        db.flush()
        setting_id = setting.id
        tare_source = "MANUAL_SAVED"

    if not record.machine_plu_name:
        record.machine_plu_name = ctx["sticker_plu"]
    if not record.grade_type:
        record.grade_type = effective_grade
    if not record.category:
        record.category = effective_category
    if record.film_width_mm is None:
        record.film_width_mm = width
    if record.core_size_mm is None:
        record.core_size_mm = core
    record.tare_weight = float(tare_weight)
    record.tare_weight_setting_id = setting_id
    record.tare_source = tare_source
    record.net_weight = net
    record.inventory_sync_status = SYNC_PENDING
    record.inventory_sync_error = ""
    post_record_to_inventory(db, record)
    _sync_transaction_weights(db, record)
    db.commit()
    return record


def edit_production_record(
    db: Session, record: ProductionRecord, changes: dict[str, Any], user_name: str
) -> ProductionRecord:
    """Safely edit a production record.

    If stock-affecting fields change, reverse the existing movement, update the
    row, then repost exactly once. Transaction history is preserved.
    """
    ctx = _record_context(db, record)
    allowed = {
        "product_name", "machine_plu_name", "size", "core_size_mm", "grade",
        "grade_type", "category", "film_width_mm", "micron", "production_date",
        "box_number", "barcode", "gross_weight", "tare_weight", "net_weight",
        "remark",
    }
    data = {k: v for k, v in changes.items() if k in allowed and v is not None}

    # Validate duplicate box / barcode against other records.
    new_product_id = record.product_id
    new_date = data.get("production_date", record.production_date)
    new_box = str(data.get("box_number", record.box_number))
    new_size = str(data.get("size", record.size))
    new_barcode = data.get("barcode", record.barcode)
    conflict_stmt = select(ProductionRecord).where(
        ProductionRecord.id != record.id,
        ProductionRecord.product_id == new_product_id,
        ProductionRecord.production_date == new_date,
        ProductionRecord.box_number == new_box,
        func.lower(func.replace(ProductionRecord.size, " ", "")) == normalize_size(new_size),
    )
    if db.scalars(conflict_stmt).first():
        raise BoxConflictError(
            f"Box number '{new_box}' already exists for size '{new_size}' on {new_date}."
        )
    if new_barcode:
        bc = db.scalars(
            select(ProductionRecord).where(
                ProductionRecord.id != record.id,
                ProductionRecord.barcode == new_barcode,
            )
        ).first()
        if bc:
            raise DuplicateTransactionError(f"Barcode '{new_barcode}' already exists.")

    old_net = float(record.net_weight) if record.net_weight is not None else None
    new_gross = float(data.get("gross_weight", record.gross_weight or 0))
    new_tare = data.get("tare_weight", record.tare_weight)
    new_net = data.get("net_weight", record.net_weight)
    if new_tare is not None:
        new_tare = float(new_tare)
        if new_tare < 0:
            raise ValueError("Tare weight cannot be negative.")
        if "net_weight" not in data:
            new_net = round(new_gross - new_tare, 3)
    if new_net is not None:
        new_net = float(new_net)
        if new_net < 0:
            raise ValueError("Net weight cannot be negative.")
    if new_gross <= 0:
        raise ValueError("Gross weight must be greater than zero.")

    stock_affecting = any(
        key in data for key in
        ("gross_weight", "tare_weight", "net_weight", "production_date",
         "box_number", "size", "product_name", "machine_plu_name")
    ) or (new_net != old_net)

    if stock_affecting and old_net is not None:
        reverse_and_remove_ref(db, REF_TYPE, record.id)
        record.inventory_movement_id = None
        record.inventory_sync_status = SYNC_PENDING
        record.inventory_sync_error = ""

    for key, value in data.items():
        if key in {"grade_type", "category"}:
            value = str(value).upper()
        if key == "size":
            width, detected_category, display_size = parse_sticker_size(str(value))
            record.size = display_size
            if "film_width_mm" not in data:
                record.film_width_mm = width
            if "category" not in data:
                record.category = detected_category
            continue
        setattr(record, key, value)

    if not record.machine_plu_name:
        record.machine_plu_name = ctx["sticker_plu"]
    if not record.grade_type:
        record.grade_type = ctx["grade_type"]
    if not record.category:
        record.category = ctx["category"]
    if record.film_width_mm is None:
        record.film_width_mm = ctx["film_width_mm"]
    if record.core_size_mm is None:
        record.core_size_mm = ctx["core_size_mm"]
    if record.tare_source == "" and record.tare_weight is not None:
        record.tare_source = "MANUAL"
    if "tare_weight" in data:
        # A manually edited tare no longer comes from a configured setting;
        # clear the stale FK so the audit trail matches the new value.
        record.tare_source = "MANUAL"
        record.tare_weight_setting_id = None

    record.gross_weight = new_gross
    record.tare_weight = new_tare
    record.net_weight = new_net
    if new_net is None:
        record.inventory_sync_status = SYNC_PENDING
        record.inventory_sync_error = "Tare/net not set; manual review required."
    else:
        post_record_to_inventory(db, record)
    _sync_transaction_weights(db, record)
    db.commit()
    return record


def retry_failed_transaction(
    db: Session, txn_id: int, *, dry_run: bool = True
) -> dict[str, Any]:
    """Retry a FAILED transaction using its ORIGINAL row and UID.

    Never calls ingest_weighing_transaction, which would treat the existing UID
    as a duplicate. Existing transaction history is preserved.
    """
    txn = db.get(WeighingTransaction, txn_id)
    if txn is None:
        raise ValueError("Transaction not found.")
    if txn.status != TXN_FAILED:
        raise ValueError(f"Transaction {txn_id} is not FAILED (status={txn.status}).")

    try:
        raw = json.loads(txn.raw_payload or "{}")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Original raw_payload is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("Original raw_payload is not an object.")
    raw["transaction_id"] = txn.transaction_uid
    try:
        payload = WeighingTransactionIn(**raw)
    except ValidationError as exc:
        raise ValueError(f"Original raw_payload is invalid: {exc}") from exc

    pr = payload.model_dump()
    sticker = str(pr.get("product") or "").strip()
    width, category, display_size = parse_sticker_size(pr.get("size") or "")
    grade_type = derive_grade_type(pr)
    core = normalize_core_size(pr.get("core_size_mm"))
    if core is None:
        core = derive_core_size_mm(sticker)
    setting = find_tare_setting(
        db, display_size, core, grade_type=grade_type, category=category,
    )
    gross = float(pr.get("gross_weight") or 0)
    proposed_tare = float(setting.tare_weight) if setting else None
    expected_net = round(gross - proposed_tare, 3) if proposed_tare is not None else None

    uid_count = db.scalar(
        select(func.count()).select_from(WeighingTransaction)
        .where(WeighingTransaction.transaction_uid == txn.transaction_uid)
    ) or 0
    reasons: list[str] = []
    if uid_count != 1:
        reasons.append(f"uid_count={uid_count}")
    if txn.production_record_id is not None:
        reasons.append(f"linked_record={txn.production_record_id}")
    if (txn.duplicate_count or 0) > 0:
        reasons.append("duplicate_count>0")
    if grade_type == GRADE_UNKNOWN:
        reasons.append("ambiguous_grade_type")
    if setting is None:
        reasons.append("no_active_effective_tare")
    if expected_net is None:
        reasons.append("no_expected_net")
    elif expected_net < 0:
        reasons.append("negative_expected_net")

    # Box conflict check against existing production records. A missing
    # Stretch Film master is a configuration problem: report it in the preview
    # rather than raising out of the dry-run (the transaction stays FAILED).
    try:
        product = resolve_product_for_transaction(
            db, payload.product_id, payload.product, payload.item_code
        )
    except ValueError as exc:
        product = None
        reasons.append(f"missing_product_mapping: {exc}")
    if product is None:
        if "missing_product_mapping" not in " ".join(reasons):
            reasons.append("missing_product_mapping")
    else:
        conflict = find_box_conflict(
            db,
            product_id=product.id,
            production_date=payload.production_date,
            box_number=payload.box_number,
            size=display_size,
            core_size_mm=core,
            batch_remark=payload.remark or "",
        )
        if conflict:
            reasons.append(f"box_conflict_record={conflict.id}")

    preview = {
        "transaction_id": txn.id,
        "transaction_uid": txn.transaction_uid,
        "sticker_plu": sticker,
        "size": display_size,
        "category": category,
        "grade_type": grade_type,
        "core_size_mm": core,
        "gross_weight": gross,
        "proposed_tare": proposed_tare,
        "expected_net": expected_net,
        "reason": "; ".join(reasons) if reasons else "eligible",
        "reuses_original_uid": True,
    }
    if dry_run or reasons:
        return {"dry_run": dry_run, "eligible": not reasons, "row": preview}

    try:
        with db.begin_nested():
            record = _process_transaction(db, txn, payload, user_name=f"retry:{txn.transaction_uid}")
        txn.status = TXN_PROCESSED
        txn.error_message = ""
        txn.processed_at = datetime.utcnow()
        txn.production_record_id = record.id
        _sync_transaction_weights(db, record)
        db.commit()
        preview["production_record_id"] = record.id
        preview["status"] = TXN_PROCESSED
        return {"dry_run": False, "eligible": True, "row": preview}
    except Exception as exc:
        txn.status = TXN_FAILED
        txn.error_message = str(exc)[:2000]
        txn.processed_at = datetime.utcnow()
        db.commit()
        preview["reason"] = str(exc)[:2000]
        preview["status"] = TXN_FAILED
        return {"dry_run": False, "eligible": False, "row": preview}


def retry_failed_transactions(
    db: Session, *, dry_run: bool = True, scope: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Dry-run/retry only the verified failed-transaction scope."""
    scope = scope or load_verified_failed_scope()
    ids = [int(x) for x in scope.get("potentially_retryable_ids", [])]
    manual_ids = set(int(x) for x in scope.get("manual_review_ids", []))
    rows = []
    eligible = 0
    for txn_id in ids:
        result = retry_failed_transaction(db, txn_id, dry_run=dry_run)
        rows.append(result["row"])
        if result["eligible"]:
            eligible += 1
    return {
        "dry_run": dry_run,
        "scope_count": len(ids),
        "manual_review_ids": sorted(manual_ids),
        "eligible_count": eligible,
        "rows": rows,
    }


def grouped_summary(db: Session, group_by: str) -> dict[str, Any]:
    """Grouped production totals for modern summary views."""
    group_by = (group_by or "category").lower()
    allowed = {"grade_type", "category", "variant", "film_size", "date"}
    if group_by not in allowed:
        raise ValueError(f"Unsupported group_by={group_by!r}")
    rows = db.scalars(select(ProductionRecord)).all()
    buckets: dict[str, dict[str, float]] = defaultdict(lambda: {
        "total_boxes": 0, "gross": 0.0, "tare": 0.0, "net": 0.0,
        "ready_boxes": 0, "tare_missing": 0,
    })
    for r in rows:
        if group_by == "grade_type":
            key = (r.grade_type or "UNKNOWN").upper()
        elif group_by == "category":
            key = (r.category or "REGULAR").upper()
        elif group_by == "variant":
            m = re.search(r"STRETCH\s+(?:FILM|FIM)\s*-\s*(XL|S|M|L)\b",
                          r.machine_plu_name or r.product_name or "")
            key = m.group(1).upper() if m else "OTHER"
        elif group_by == "film_size":
            width, _, display_size = parse_sticker_size(r.size)
            key = str(width) if width is not None else (display_size or "(no size)")
        else:
            key = str(r.production_date)
        b = buckets[key]
        b["total_boxes"] += 1
        b["gross"] += float(r.gross_weight or 0)
        b["tare"] += float(r.tare_weight or 0)
        b["net"] += float(r.net_weight or 0)
        if r.net_weight is None:
            b["tare_missing"] += 1
        else:
            b["ready_boxes"] += 1
    items = [
        {
            "group": key,
            "total_boxes": int(v["total_boxes"]),
            "total_gross_weight": round(v["gross"], 3),
            "total_tare_weight": round(v["tare"], 3),
            "total_net_weight": round(v["net"], 3),
            "ready_boxes": int(v["ready_boxes"]),
            "tare_missing": int(v["tare_missing"]),
        }
        for key, v in sorted(buckets.items(), key=lambda kv: kv[0])
    ]
    return {"group_by": group_by, "items": items}



def delete_record_and_reverse_stock(db: Session, record: ProductionRecord) -> None:
    """Delete a production record and reverse its stock effect (if posted)."""
    reverse_and_remove_ref(db, REF_TYPE, record.id)
    if record.machine_transaction_id:
        txn = db.get(WeighingTransaction, record.machine_transaction_id)
        if txn is not None:
            txn.production_record_id = None
            txn.error_message = (
                f"Production record #{record.id} deleted; transaction kept for audit."
            )
    db.delete(record)
