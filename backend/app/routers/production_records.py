"""Box-wise Production Records + Tare Weight Settings + Machine Integration.

All routes share the `/production` prefix with the existing production router.
This router MUST be included BEFORE `routers/production.py` in main.py so the
static paths below (/records, /settings/…, /machine/…) win over the existing
`/production/{order_id}` int-parameter routes.

Business rules implemented here:
  * Net Weight = Gross Weight - Tare Weight (tare resolved per Film Size +
    Core Size at capture time and stored on the record — historical records
    never change).
  * Inventory receives NET weight only, exactly once per box, traceable via
    inventory_movement_id <-> stock_movements (ref_type='production_record').
  * Duplicate transactions never create duplicate records or duplicate stock.
  * No customer / sales-order fields anywhere in this workflow.
"""
import csv
import hashlib
import hmac
import io
import json
import re
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from ..auth import CurrentUser, AllStaff, ManagerOrAdmin
from ..config import settings
from ..crud import get_or_404, write_audit
from ..database import get_db
from ..models import (
    BridgeHeartbeat, MachineConnection, MachineRawFrame, ProductionRecord,
    TareWeightSetting, WeighingTransaction,
)
from ..schemas import (
    BridgeHeartbeatIn, MachineConfigIn, MachineFrameIn, MachineHeartbeatIn,
    ManualTareIn, ProductionRecordUpdate, RecalculationApprovalIn,
    TareWeightSettingIn, TareWeightSettingUpdate, WeighingTransactionIn,
)
from ..services import machine_integration as mi
from ..services import weighing_service as ws
from ..services import weighing_tcp

router = APIRouter(prefix="/production", tags=["production-records"])
logger = logging.getLogger("kalika")

IST = timezone(timedelta(hours=5, minutes=30))   # Asia/Kolkata has no DST


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------
def _iso_utc(value: datetime | None) -> str | None:
    """Stable UTC wire format (Z suffix) — never a local/server clock string."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _weighing_fields(value: datetime | None, source: str = "") -> dict:
    """Date/time are derived for display in IST; storage stays UTC."""
    if value is None:
        return {
            "weighed_at": None,
            "weighing_date": None,
            "weighing_time": None,
            "weighed_at_source": (source or "").upper() or None,
        }
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    local = value.astimezone(IST)
    return {
        "weighed_at": _iso_utc(value),
        "weighing_date": local.date().isoformat(),
        "weighing_time": local.strftime("%H:%M:%S"),
        "weighed_at_source": (source or "").upper() or None,
    }


def _raw_payload_product_name(txn: WeighingTransaction | None) -> str | None:
    """Return the original machine PLU name stored in the weighing inbox.

    ProductionRecord.product_name is the common Product Master model (currently
    the legacy "STRETCH FIM - M"). For operator-facing records we display the
    exact PLU name printed by the machine, without changing product_id or any
    historical row.
    """
    if txn is None or not txn.raw_payload:
        return None
    try:
        raw = json.loads(txn.raw_payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    value = raw.get("product") or raw.get("product_name") or raw.get("plu_name")
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return None


def _display_product_name(r: ProductionRecord) -> str:
    """Operator-facing product name: exact sticker PLU first.

    Product Master model is only a fallback and must never override a
    transaction-specific variant name.
    """
    return (
        (r.machine_plu_name or "").strip()
        or _raw_payload_product_name(r.transaction)
        or r.product_name
        or (r.product.model if r.product else "")
        or ""
    )


def _serialize_record(r: ProductionRecord) -> dict:
    p = r.product
    txn = r.transaction
    return {
        "id": r.id,
        "box_number": r.box_number,
        "barcode": r.barcode,
        "product_id": r.product_id,
        "product": {"id": p.id, "model": p.model, "item_code": p.item_code,
                    "uom": p.uom} if p else None,
        "product_name": _display_product_name(r),
        "machine_plu_name": r.machine_plu_name or _display_product_name(r),
        "size": r.size, "core_size_mm": r.core_size_mm,
        "grade": r.grade, "grade_type": r.grade_type,
        "category": r.category, "film_width_mm": r.film_width_mm,
        "micron": r.micron,
        "production_date": r.production_date,
        **_weighing_fields(r.weighed_at, r.weighed_at_source or ""),
        "gross_weight": r.gross_weight,
        "tare_weight": r.tare_weight,
        "tare_source": r.tare_source or "",
        "net_weight": r.net_weight,
        "record_status": "READY" if r.net_weight is not None else "TARE_MISSING",
        "remark": r.remark,
        "machine_transaction_id": r.machine_transaction_id,
        "transaction_uid": txn.transaction_uid if txn else None,
        "source": txn.source if txn else None,
        "inventory_sync_status": r.inventory_sync_status,
        "inventory_sync_error": r.inventory_sync_error or "",
        "inventory_movement_id": r.inventory_movement_id,
        "created_by": r.created_by or "",
        "created_at": r.created_at,
    }


def _serialize_txn(t: WeighingTransaction) -> dict:
    return {
        "id": t.id,
        "transaction_uid": t.transaction_uid,
        "machine_id": t.machine_id,
        "source": t.source,
        "barcode": t.barcode,
        "box_number": t.box_number,
        "production_date": t.production_date,
        **_weighing_fields(t.weighed_at, t.weighed_at_source or ""),
        "gross_weight": t.gross_weight,
        "tare_weight": t.tare_weight,
        "net_weight": t.net_weight,
        "status": t.status,
        "error_message": t.error_message or "",
        "duplicate_count": t.duplicate_count,
        "production_record_id": t.production_record_id,
        "received_at": t.received_at,
        "processed_at": t.processed_at,
        # Original machine payload (read-only) so a failed transaction can be
        # inspected/retried from the UI without a second DB lookup.
        "raw_payload": t.raw_payload or "",
    }


def _serialize_setting(s: TareWeightSetting) -> dict:
    return {
        "id": s.id, "size": s.size, "core_size_mm": s.core_size_mm,
        "tare_weight": s.tare_weight, "uom": s.uom,
        "is_active": s.is_active, "notes": s.notes or "",
        "grade_type": s.grade_type or "HAND",
        "category": s.category or "REGULAR",
        "film_width_mm": s.film_width_mm,
        "created_by": s.created_by or "", "updated_by": s.updated_by or "",
        "created_at": s.created_at, "updated_at": s.updated_at,
    }


def _serialize_frame(f: MachineRawFrame) -> dict:
    return {
        "id": f.id,
        "device_host": f.device_host,
        "device_port": f.device_port,
        "machine_id": f.machine_id,
        "raw_text": f.raw_text,
        "raw_hex": f.raw_hex,
        "parser_status": f.parser_status,
        "barcode": f.barcode or "",
        "gross_weight": f.gross_weight,
        "transaction_id": f.transaction_id or "",
        "error_message": f.error_message or "",
        "created_at": f.created_at,
    }



def _legacy_size_core_conflict(db, size, core, *, exclude_id=None):
    """Find a row sharing the legacy (size, core_size_mm) key.

    The legacy UniqueConstraint on ("size", "core_size_mm") predates the
    grade_type/category columns. A Machine/Maxion/SP row reusing the same
    printed size text as a Hand Grade row passes the grade-aware duplicate
    check but violates the legacy constraint, which previously surfaced as an
    unhandled HTTP 500 instead of a clear 409.
    """
    stmt = select(TareWeightSetting).where(TareWeightSetting.size == size)
    if core is None:
        stmt = stmt.where(TareWeightSetting.core_size_mm.is_(None))
    else:
        stmt = stmt.where(TareWeightSetting.core_size_mm == core)
    if exclude_id is not None:
        stmt = stmt.where(TareWeightSetting.id != exclude_id)
    return db.scalars(stmt).first()


def _legacy_conflict_message(row, size, core):
    return (
        f"A tare setting with Film Size '{size}' / core "
        f"{core if core is not None else 'legacy'} already exists as "
        f"{(row.grade_type or 'HAND')}/{(row.category or 'REGULAR')} "
        f"(id {row.id}, tare {row.tare_weight:g} kg). Use a distinct Film Size "
        f"text such as '500 MACHINE' - the numeric width is still parsed from "
        f"the leading number - or apply the approved migration that removes "
        f"the legacy (size, core_size_mm) uniqueness constraint."
    )

def _apply_filters(stmt, *, search, product_id, size, grade, date_from, date_to,
                   sync_status, record_status, category="", grade_type="", variant=""):
    if search:
        like = f"%{search}%"
        stmt = stmt.outerjoin(
            WeighingTransaction,
            ProductionRecord.machine_transaction_id == WeighingTransaction.id,
        )
        stmt = stmt.where(or_(
            ProductionRecord.box_number.ilike(like),
            ProductionRecord.barcode.ilike(like),
            ProductionRecord.product_name.ilike(like),
            ProductionRecord.machine_plu_name.ilike(like),
            ProductionRecord.category.ilike(like),
            ProductionRecord.grade_type.ilike(like),
            ProductionRecord.remark.ilike(like),
            WeighingTransaction.raw_payload.ilike(like),
        ))
    if product_id:
        stmt = stmt.where(ProductionRecord.product_id == product_id)
    if size:
        stmt = stmt.where(func.lower(func.replace(ProductionRecord.size, " ", ""))
                          == ws.normalize_size(size))
    if grade:
        stmt = stmt.where(ProductionRecord.grade.ilike(f"%{grade}%"))
    if category:
        stmt = stmt.where(ProductionRecord.category == category.upper())
    if grade_type:
        stmt = stmt.where(ProductionRecord.grade_type == grade_type.upper())
    if variant:
        stmt = stmt.where(ProductionRecord.machine_plu_name.ilike(
            f"%STRETCH FILM - {variant.upper()}%"))
    if date_from:
        stmt = stmt.where(ProductionRecord.production_date >= date.fromisoformat(date_from))
    if date_to:
        stmt = stmt.where(ProductionRecord.production_date <= date.fromisoformat(date_to))
    if sync_status:
        stmt = stmt.where(ProductionRecord.inventory_sync_status == sync_status.upper())
    if record_status == "TARE_MISSING":
        stmt = stmt.where(ProductionRecord.net_weight.is_(None))
    elif record_status == "READY":
        stmt = stmt.where(ProductionRecord.net_weight.is_not(None))
    return stmt


# ===========================================================================
# Tare Weight Settings  (/production/settings/tare-weights)
# ===========================================================================
@router.get("/settings/tare-weights", response_model=dict)
def list_tare_settings(db: Annotated[Session, Depends(get_db)], _: CurrentUser):
    rows = db.scalars(
        select(TareWeightSetting).order_by(
            TareWeightSetting.grade_type, TareWeightSetting.category,
            TareWeightSetting.film_width_mm, TareWeightSetting.core_size_mm,
            TareWeightSetting.size, TareWeightSetting.id)
    ).all()
    return {"items": [_serialize_setting(s) for s in rows], "total": len(rows)}


@router.get("/settings/tare-weights/{setting_id}/pending-preview", response_model=dict)
def tare_setting_pending_preview(setting_id: int,
                                 db: Annotated[Session, Depends(get_db)],
                                 _: CurrentUser):
    """READ-ONLY preview of PENDING Tare Missing records for one setting."""
    try:
        return ws.find_recalc_candidates(db, setting_id=setting_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/settings/tare-weights", response_model=dict, status_code=status.HTTP_201_CREATED)
def create_tare_setting(body: TareWeightSettingIn, db: Annotated[Session, Depends(get_db)],
                        user: ManagerOrAdmin):
    core = ws.normalize_core_size(body.core_size_mm)
    width, _detected_category, original_size = ws.parse_sticker_size(body.size)
    effective_width = body.film_width_mm or width
    if body.category == "PRINTING":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Printing (PRK) uses the Regular Hand Grade setting; do not create a duplicate PRK setting.",
        )
    if effective_width is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Film Size must start with a numeric width, e.g. 500 or 500 PRK.",
        )
    if ws.tare_setting_exists(
        db, original_size, core, grade_type=body.grade_type, category=body.category
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"An active tare already exists for {body.grade_type}/"
                f"{body.category}/{effective_width}mm/core {core}"
            ),
        )
    legacy = _legacy_size_core_conflict(db, original_size, core)
    if legacy:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_legacy_conflict_message(legacy, original_size, core),
        )
    s = TareWeightSetting(
        size=original_size,
        core_size_mm=core,
        tare_weight=body.tare_weight, uom=body.uom or "kg",
        is_active=body.is_active,
        notes=body.notes or "",
        grade_type=body.grade_type,
        category=body.category,
        film_width_mm=effective_width,
        created_by=user.full_name or user.username,
        updated_by=user.full_name or user.username,
    )
    db.add(s)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Tare setting conflicts with an existing row "
                "(grade/category/width/core or size/core). Use a distinct Film "
                "Size text for a different grade/category variant."
            ),
        )
    db.refresh(s)
    write_audit(db, user, "CREATE", "tare_weight_settings", s.id,
                f"Tare weight {s.tare_weight:g} {s.uom} for {s.grade_type}/"
                f"{s.category}/{s.film_width_mm}mm/core {s.core_size_mm}")
    out = _serialize_setting(s)
    # Read-only detection only: never recalculate on save.
    out["pending_recalc_count"] = ws.count_recalc_candidates(db, setting_id=s.id)
    return out


@router.patch("/settings/tare-weights/{setting_id}", response_model=dict)
def update_tare_setting(setting_id: int, body: TareWeightSettingUpdate,
                        db: Annotated[Session, Depends(get_db)], user: ManagerOrAdmin):
    """Edit a setting. Historical production records keep the tare value that
    was applied at capture time — only future records use the new value."""
    s = get_or_404(db, TareWeightSetting, setting_id)
    data = body.model_dump(exclude_unset=True)
    effective_size = data.get("size") or s.size
    effective_core = (
        ws.normalize_core_size(data["core_size_mm"])
        if data.get("core_size_mm") is not None else ws.normalize_core_size(s.core_size_mm)
    )
    effective_grade = (data.get("grade_type") or s.grade_type or "HAND").upper()
    effective_category = (data.get("category") or s.category or "REGULAR").upper()
    width, _detected_category, original_size = ws.parse_sticker_size(effective_size)
    effective_width = data.get("film_width_mm") or width or s.film_width_mm
    if effective_category == "PRINTING":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Printing (PRK) uses the Regular Hand Grade setting; do not create a duplicate PRK setting.",
        )
    if effective_width is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Film Size must start with a numeric width.",
        )
    if ws.tare_setting_exists(
        db, original_size, effective_core, exclude_id=s.id,
        grade_type=effective_grade, category=effective_category,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"An active tare already exists for {effective_grade}/"
                f"{effective_category}/{effective_width}mm/core {effective_core}"
            ),
        )
    legacy = _legacy_size_core_conflict(db, original_size, effective_core, exclude_id=s.id)
    if legacy:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_legacy_conflict_message(legacy, original_size, effective_core),
        )
    data["grade_type"] = effective_grade
    data["category"] = effective_category
    data["film_width_mm"] = effective_width
    for key, value in data.items():
        if value is not None and hasattr(s, key):
            setattr(s, key, " ".join(value.split()).strip() if key == "size" else value)
    s.updated_by = user.full_name or user.username
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tare setting conflicts with an existing row (size/core or effective key)."
        )
    db.refresh(s)
    write_audit(db, user, "UPDATE", "tare_weight_settings", s.id,
                f"Updated tare weight for {s.grade_type}/{s.category}/"
                f"{s.film_width_mm}mm/core {s.core_size_mm}",
                changes=data)
    out = _serialize_setting(s)
    # Covers activation as well as edits: read-only detection only.
    out["pending_recalc_count"] = ws.count_recalc_candidates(db, setting_id=s.id)
    return out


@router.delete("/settings/tare-weights/{setting_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tare_setting(setting_id: int, db: Annotated[Session, Depends(get_db)],
                        user: ManagerOrAdmin):
    """Delete a setting. Existing production records are unaffected (they store
    the tare value applied at capture time)."""
    s = get_or_404(db, TareWeightSetting, setting_id)
    db.delete(s)
    db.commit()
    write_audit(db, user, "DELETE", "tare_weight_settings", setting_id,
                f"Deleted tare weight setting for size {s.size}"
                + (f" / core {s.core_size_mm:g} mm" if s.core_size_mm is not None else ""))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ===========================================================================
# Machine Integration  (/production/machine/…)  — preparation only
# ===========================================================================
@router.get("/machine/status", response_model=dict)
def machine_status(db: Annotated[Session, Depends(get_db)], _: CurrentUser):
    """Integration status: connection info, counters and last activity.

    Status is Awaiting Configuration / Connected / Disconnected. No live
    machine communication is performed by this endpoint.
    """
    conn = mi.get_or_create_connection(db)
    counts = dict(
        db.execute(
            select(WeighingTransaction.status, func.count())
            .group_by(WeighingTransaction.status)
        ).all()
    )
    today_start = datetime.combine(date.today(), datetime.min.time())
    received_today = db.scalar(
        select(func.count()).select_from(WeighingTransaction)
        .where(WeighingTransaction.received_at >= today_start)
    ) or 0
    last_txn = db.scalars(
        select(WeighingTransaction).order_by(WeighingTransaction.received_at.desc()).limit(1)
    ).first()
    last_record = db.scalars(
        select(ProductionRecord).order_by(ProductionRecord.created_at.desc()).limit(1)
    ).first()
    return {
        "connection": mi.serialize_connection(conn),
        "counters": {
            "received_today": received_today,
            "processed": counts.get(ws.TXN_PROCESSED, 0),
            "failed": counts.get(ws.TXN_FAILED, 0),
            "duplicate": counts.get(ws.TXN_DUPLICATE, 0),
            "total": sum(counts.values()),
        },
        "last_transaction": _serialize_txn(last_txn) if last_txn else None,
        "last_record": _serialize_record(last_record) if last_record else None,
        # PRIMARY production connection status: the standalone office-PC
        # Windows Bridge, fed by its authenticated heartbeat.
        "bridge": _bridge_status_block(db, conn),
        # Optional internal ERP TCP receiver (separate; not used by the
        # standalone Bridge integration).
        "receiver": weighing_tcp.weighing_tcp_receiver.status(),
        "integration_note": (
            "TCP receiver listens for the Galaxy BS44 print stream forwarded by "
            "the USR-TCP232-302. It is opt-in: WEIGHING_TCP_ENABLED=true plus a "
            "saved TCP_IP connection (or an explicit manager Start action). "
            "RS232 / USB Serial / vendor API remain preparation-only placeholders; "
            "SIMULATION demonstrates the workflow without a real machine."
        ),
    }


@router.put("/machine/config", response_model=dict)
def save_machine_config(body: MachineConfigIn, db: Annotated[Session, Depends(get_db)],
                        user: ManagerOrAdmin):
    """Save connection configuration placeholders. Never opens a connection."""
    try:
        conn = mi.save_connection_config(
            db, name=body.name, connection_type=body.connection_type,
            config=body.config, notes=body.notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    write_audit(db, user, "UPDATE", "machine_connections", conn.id,
                f"Saved machine connection config ({conn.connection_type})")
    return mi.serialize_connection(conn)


@router.post("/machine/receiver/start", response_model=dict)
def start_tcp_receiver(db: Annotated[Session, Depends(get_db)], user: ManagerOrAdmin):
    """Open the weighing TCP listener (manager/admin only).

    Requires a saved TCP_IP connection config. This is an explicit runtime
    action — no DB row is changed by opening the socket.
    """
    conn = db.scalar(select(MachineConnection).order_by(MachineConnection.id).limit(1))
    if conn is None or conn.connection_type != "TCP_IP":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Save the machine connection as TCP_IP before starting the receiver",
        )
    try:
        result = weighing_tcp.weighing_tcp_receiver.start()
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    write_audit(db, user, "UPDATE", "machine_connections", conn.id,
                f"Started weighing TCP receiver on {result['host']}:{result['port']}")
    return result


@router.post("/machine/receiver/stop", response_model=dict)
def stop_tcp_receiver(db: Annotated[Session, Depends(get_db)], user: ManagerOrAdmin):
    """Close the weighing TCP listener (manager/admin only)."""
    result = weighing_tcp.weighing_tcp_receiver.stop()
    conn = db.scalar(select(MachineConnection).order_by(MachineConnection.id).limit(1))
    if conn is not None:
        write_audit(db, user, "UPDATE", "machine_connections", conn.id,
                    "Stopped weighing TCP receiver")
    return result


@router.post("/machine/scan", response_model=dict)
@router.post("/machine/transactions", response_model=dict)
def receive_machine_transaction(body: WeighingTransactionIn,
                                db: Annotated[Session, Depends(get_db)],
                                user: CurrentUser):
    """**Machine data receiving API** — the integration endpoint.

    Accepts one weighing transaction (standard internal schema) and processes
    it through validation -> dedupe -> tare -> net -> record -> inventory.
    Always answers with the transaction status instead of raising for
    business-rule failures, so a machine gateway can log the outcome:
    201 PROCESSED / 200 DUPLICATE / 200 FAILED.
    """
    conn = mi.get_or_create_connection(db)
    result = ws.ingest_weighing_transaction(db, body, source=ws.SOURCE_MACHINE,
                                            user_name=user.full_name or user.username)
    mi.mark_seen(db, conn)
    out = {
        "status": result["status"],
        "duplicate": result["duplicate"],
        "error": result["error"],
        "transaction": _serialize_txn(result["transaction"]),
        "record": _serialize_record(result["record"]) if result["record"] else None,
    }
    if result["ok"]:
        return JSONResponse(status_code=status.HTTP_201_CREATED,
                            content=json.loads(json.dumps(out, default=str)))
    return out


@router.post("/machine/heartbeat", response_model=dict)
def receive_machine_heartbeat(
    body: MachineHeartbeatIn,
    db: Annotated[Session, Depends(get_db)],
    _: CurrentUser,
):
    conn = mi.record_bridge_heartbeat(
        db,
        status=body.status,
        health_status=body.health_status,
        device_id=body.device_id,
        device_mac=body.device_mac,
        device_host=body.device_host,
        device_port=body.device_port,
        com_port=body.com_port,
        scanner_interface=body.scanner_interface,
        parser_mode=body.parser_mode,
        dry_run=body.dry_run,
        gcs_upload_enabled=body.gcs_upload_enabled,
        error_message=body.error_message,
        last_barcode=body.last_barcode,
        last_gross_weight=body.last_gross_weight,
        last_byte_at=body.last_byte_at,
        last_valid_reading_at=body.last_valid_reading_at,
        reading_age_seconds=body.reading_age_seconds,
        sequence=body.sequence,
        error_breakdown=body.error_breakdown,
        frame_counts=body.frame_counts,
        reading_counts=body.reading_counts,
        queue_counts=body.queue_counts,
        poll_interval_seconds=body.poll_interval_seconds,
        diagnostics_generated_at=body.diagnostics_generated_at,
    )
    logger.info("machine.heartbeat.received", extra={
        "event": "machine.heartbeat.received",
        "component": "machine",
        "device_id": body.device_id,
        "barcode": body.last_barcode,
        "parser_status": body.parser_mode,
    })
    return mi.serialize_connection(conn)


@router.post("/machine/frames", response_model=dict, status_code=status.HTTP_201_CREATED)
def receive_machine_frame(
    body: MachineFrameIn,
    db: Annotated[Session, Depends(get_db)],
    _: CurrentUser,
):
    frame = MachineRawFrame(
        device_host=body.device_host,
        device_port=body.device_port,
        machine_id=body.machine_id,
        raw_text=body.raw_text,
        raw_hex=body.raw_hex,
        parser_status=body.parser_status,
        barcode=body.barcode,
        gross_weight=body.gross_weight,
        transaction_id=body.transaction_id,
        error_message=body.error_message,
    )
    db.add(frame)
    db.commit()
    db.refresh(frame)
    logger.info("machine.frame.received", extra={
        "event": "machine.frame.received",
        "component": "machine",
        "device_id": body.device_id,
        "machine_id": body.machine_id,
        "barcode": body.barcode,
        "transaction_id": body.transaction_id,
        "parser_status": body.parser_status,
    })
    return _serialize_frame(frame)


@router.get("/machine/frames", response_model=dict)
def list_machine_frames(
    db: Annotated[Session, Depends(get_db)], _: CurrentUser,
    parser_status: str = "",
    search: str = "",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
):
    stmt = select(MachineRawFrame)
    if parser_status:
        stmt = stmt.where(MachineRawFrame.parser_status == parser_status.upper())
    if search:
        like = f"%{search}%"
        stmt = stmt.where(or_(
            MachineRawFrame.raw_text.ilike(like),
            MachineRawFrame.barcode.ilike(like),
            MachineRawFrame.transaction_id.ilike(like),
            MachineRawFrame.error_message.ilike(like),
        ))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(
        stmt.order_by(MachineRawFrame.created_at.desc(), MachineRawFrame.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    return {
        "items": [_serialize_frame(f) for f in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


def _bridge_secrets() -> tuple[str, str]:
    """Return configured raw token and/or digest, validating the digest."""
    token = (settings.WEIGHING_BRIDGE_TOKEN or "").strip()
    digest = (settings.WEIGHING_BRIDGE_TOKEN_SHA256 or "").strip().lower()
    if not token and not digest:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "Bridge service credential is not configured")
    if digest and not re.fullmatch(r"[0-9a-f]{64}", digest):
        # Never treat a malformed secret as a rejected client token: it would
        # lock out the Bridge and hide a deployment/configuration mistake.
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "Bridge token digest is invalid")
    return token, digest


def _validate_bridge_token(authorization: str | None) -> None:
    """Authenticate the standalone Python Bridge with a service credential.

    ``WEIGHING_BRIDGE_TOKEN`` and ``WEIGHING_BRIDGE_TOKEN_SHA256`` may both be
    configured during rotation; either one is accepted. Digest comparison is
    preferred, while a rotated raw token is not silently ignored.
    """
    token, digest = _bridge_secrets()
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Bridge token required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    supplied = authorization[7:].strip()
    try:
        supplied_bytes = supplied.encode("utf-8", "surrogatepass")
    except UnicodeError:
        supplied_bytes = b""

    valid = False
    if token:
        try:
            valid = hmac.compare_digest(
                supplied_bytes, token.encode("utf-8", "surrogatepass")
            )
        except (TypeError, UnicodeError):
            valid = False
    if not valid and digest:
        supplied_digest = hashlib.sha256(supplied_bytes).hexdigest().encode("ascii")
        valid = hmac.compare_digest(supplied_digest, digest.encode("ascii"))
    if not valid:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Invalid bridge token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _bridge_result_response(result: dict) -> dict | JSONResponse:
    out = {
        "status": result["status"],
        "duplicate": result["duplicate"],
        "error": result["error"],
        "transaction": _serialize_txn(result["transaction"]),
        "record": _serialize_record(result["record"]) if result["record"] else None,
    }
    if result["ok"]:
        return JSONResponse(status_code=status.HTTP_201_CREATED,
                            content=json.loads(json.dumps(out, default=str)))
    return out


@router.post("/machine/bridge/transactions", response_model=dict)
def receive_bridge_transaction(
    body: WeighingTransactionIn,
    db: Annotated[Session, Depends(get_db)],
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_bridge_id: Annotated[str | None, Header(alias="X-Bridge-Id")] = None,
):
    """Authenticated ingestion endpoint for the standalone Windows Bridge.

    It deliberately calls the same authoritative business service as the
    existing machine/manual paths. The Bridge never calculates tare or posts
    inventory itself.
    """
    _validate_bridge_token(authorization)
    bridge_id = (x_bridge_id or "bridge").strip()[:80] or "bridge"
    conn = mi.get_or_create_connection(db)
    result = ws.ingest_weighing_transaction(
        db, body, source=ws.SOURCE_MACHINE, user_name=f"bridge:{bridge_id}"
    )
    mi.mark_seen(db, conn)
    return _bridge_result_response(result)


# ---------------------------------------------------------------------------
# Standalone Windows Bridge heartbeat (monitoring only — never ingests weights)
# ---------------------------------------------------------------------------
BRIDGE_STALE_AFTER_SECONDS = 90


def _bridge_status_block(db: Session, conn: MachineConnection | None) -> dict:
    """Live health of the standalone office-PC Windows Bridge.

    Freshness rule: a heartbeat older than BRIDGE_STALE_AFTER_SECONDS (or no
    heartbeat at all) is reported as Disconnected and NEVER shown as live.
    Bridge process health, TCP listener health, converter connectivity,
    weighing activity and ERP sync are reported as separate facts.
    """
    converter_ip = ""
    if conn is not None and (conn.connection_type or "").upper() == "TCP_IP":
        try:
            cfg = json.loads(conn.config_json) if conn.config_json else {}
        except (ValueError, TypeError):
            cfg = {}
        converter_ip = str(cfg.get("ip_address") or "").strip()

    hb = db.scalars(
        select(BridgeHeartbeat).order_by(BridgeHeartbeat.updated_at.desc()).limit(1)
    ).first()

    base = {
        "available": False,
        "stale": True,
        "age_seconds": None,
        "bridge_connected": False,
        "bridge_state": "disconnected",
        "service_running": False,
        "tcp_listener_state": "unknown",
        "converter_state": "unknown",
        "bridge_id": None,
        "bridge_version": None,
        "tcp_host": None,
        "tcp_port": None,
        "converter_ip": converter_ip or None,
        "connected_client_ips": [],
        "last_heartbeat_at": None,
        "last_frame_received_at": None,
        "last_weight_received_at": None,
        "last_erp_sync_at": None,
        "queue": {"pending": 0, "in_flight": 0, "failed": 0, "review": 0, "total": 0},
        "note": (
            "Standalone office-PC Windows Bridge is the production weighing "
            "path. The TCP Receiver card below is the optional internal ERP "
            "listener and is not used by the standalone Bridge integration."
        ),
    }
    if hb is None:
        return base

    now = datetime.utcnow()
    age = max(0.0, (now - hb.last_heartbeat_at).total_seconds())
    fresh = age <= BRIDGE_STALE_AFTER_SECONDS
    bridge_connected = bool(fresh and hb.service_running)
    try:
        clients = [str(ip) for ip in json.loads(hb.connected_client_ips or "[]")]
    except (ValueError, TypeError):
        clients = []

    # Fall back to the connected client list when no TCP_IP ip_address is
    # saved in the machine connection config, so the dashboard never shows
    # "—" while a converter is actually connected.
    if not converter_ip and clients:
        converter_ip = clients[0]

    if not fresh:
        listener_state = "unknown"
        converter_state = "unknown"
    else:
        listener_state = "listening" if hb.tcp_listener_running else "not_listening"
        if bridge_connected and hb.tcp_listener_running:
            if converter_ip:
                converter_connected = converter_ip in clients
            else:
                converter_connected = bool(clients)
            converter_state = "connected" if converter_connected else "disconnected"
        elif bridge_connected:
            converter_state = "disconnected"
        else:
            converter_state = "disconnected"

    base.update({
        "available": True,
        "stale": not fresh,
        "age_seconds": round(age, 1),
        "bridge_connected": bridge_connected,
        "bridge_state": "connected" if bridge_connected else "disconnected",
        "service_running": bool(hb.service_running),
        "tcp_listener_running": bool(hb.tcp_listener_running),
        "tcp_listener_state": listener_state,
        "converter_state": converter_state,
        "bridge_id": hb.bridge_id,
        "bridge_version": hb.bridge_version or "",
        "tcp_host": hb.tcp_host or "",
        "tcp_port": hb.tcp_port,
        "connected_client_ips": clients,
        "last_heartbeat_at": _iso_utc(hb.last_heartbeat_at),
        "last_frame_received_at": _iso_utc(hb.last_frame_received_at),
        "last_weight_received_at": _iso_utc(hb.last_weight_received_at),
        "last_erp_sync_at": _iso_utc(hb.last_erp_sync_at),
        "queue": {
            "pending": hb.queue_pending,
            "in_flight": hb.queue_in_flight,
            "failed": hb.queue_failed,
            "review": hb.queue_review,
            "total": hb.queue_total,
        },
    })
    return base


@router.post("/machine/bridge/heartbeat", response_model=dict)
def receive_bridge_heartbeat(
    body: BridgeHeartbeatIn,
    db: Annotated[Session, Depends(get_db)],
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    x_bridge_id: Annotated[str | None, Header(alias="X-Bridge-Id")] = None,
):
    """Authenticated health ping from the standalone office-PC Windows Bridge.

    Monitoring only: accepting a heartbeat NEVER creates weighing
    transactions, production records or inventory movements. Authentication
    reuses the same Bridge service credential as the transaction endpoint;
    the payload itself carries no credentials or raw weighing frames.
    """
    _validate_bridge_token(authorization)
    bridge_id = (x_bridge_id or "").strip()[:80]
    if not bridge_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "X-Bridge-Id header is required")

    now = datetime.utcnow()
    hb = db.scalars(
        select(BridgeHeartbeat).where(BridgeHeartbeat.bridge_id == bridge_id)
    ).first()
    if hb is None:
        hb = BridgeHeartbeat(bridge_id=bridge_id, last_heartbeat_at=now)
        db.add(hb)
    hb.bridge_version = body.bridge_version.strip()[:40]
    hb.last_heartbeat_at = now
    hb.service_running = bool(body.service_running)
    hb.tcp_listener_running = bool(body.tcp_listener_running)
    hb.tcp_host = body.tcp_host.strip()[:60]
    hb.tcp_port = int(body.tcp_port)
    hb.connected_client_ips = json.dumps(body.connected_client_ips)
    hb.last_frame_received_at = body.last_frame_received_at
    hb.last_weight_received_at = body.last_weight_received_at
    hb.last_erp_sync_at = body.last_successful_erp_sync_at
    hb.queue_pending = body.queue.pending
    hb.queue_in_flight = body.queue.in_flight
    hb.queue_failed = body.queue.failed
    hb.queue_review = body.queue.review
    hb.queue_total = body.queue.total
    db.commit()
    return {"status": "OK", "bridge_id": bridge_id, "received_at": _iso_utc(now)}


@router.get("/machine/transactions", response_model=dict)
def list_machine_transactions(
    db: Annotated[Session, Depends(get_db)], _: CurrentUser,
    status_: str = Query(default="", alias="status"),
    source: str = "",
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
):
    """Integration inbox: every received transaction with its status and any
    error — the integration error log."""
    stmt = select(WeighingTransaction)
    if status_:
        stmt = stmt.where(WeighingTransaction.status == status_.upper())
    if source:
        stmt = stmt.where(WeighingTransaction.source == source.upper())
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(
        stmt.order_by(WeighingTransaction.received_at.desc(), WeighingTransaction.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    return {"items": [_serialize_txn(t) for t in rows],
            "total": total, "page": page, "page_size": page_size}


# NOTE: the static /retry-failed route is declared BEFORE the parametrised
# /{transaction_id}/retry route so it can never be swallowed by the int param.
@router.post("/machine/transactions/retry-failed", response_model=dict)
def retry_failed_transactions_endpoint(
    db: Annotated[Session, Depends(get_db)], user: ManagerOrAdmin,
    dry_run: bool = Query(True, description="Preview eligible failed transactions without retrying"),
):
    """Dry-run / retry the verified failed-transaction scope (manager/admin)."""
    try:
        result = ws.retry_failed_transactions(db, dry_run=dry_run)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if not dry_run:
        write_audit(db, user, "UPDATE", "weighing_transactions", None,
                    f"Retry failed transactions (scope={result.get('scope_count', 0)}, "
                    f"eligible={result.get('eligible_count', 0)})")
    return result


@router.post("/machine/transactions/{transaction_id}/retry", response_model=dict)
def retry_failed_transaction_endpoint(
    transaction_id: int, db: Annotated[Session, Depends(get_db)], user: ManagerOrAdmin,
    dry_run: bool = Query(True, description="Preview a failed transaction without retrying"),
):
    """Dry-run / retry a single FAILED transaction using its original row/UID."""
    try:
        result = ws.retry_failed_transaction(db, transaction_id, dry_run=dry_run)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if not dry_run:
        write_audit(db, user, "UPDATE", "weighing_transactions", transaction_id,
                    f"Retry failed transaction {transaction_id} "
                    f"(eligible={result.get('eligible', False)})")
    return result


@router.post("/machine/simulate", response_model=dict)
def simulate_machine_transaction(
    db: Annotated[Session, Depends(get_db)], user: AllStaff,
    body: WeighingTransactionIn | None = None,
):
    """SIMULATION mode — run one sample packing-slip transaction through the
    real receiving pipeline. Clearly labelled; never implies a real machine
    is connected. Optional body overrides the sample values."""
    overrides = body.model_dump(exclude_unset=True) if body else {}
    payload_data = mi.build_simulation_payload(overrides)
    if body and body.box_number:
        payload_data["box_number"] = body.box_number
    else:
        # Auto box number: next sequence for today (simulation convenience).
        today_count = db.scalar(
            select(func.count()).select_from(ProductionRecord)
            .where(ProductionRecord.production_date == date.today())
        ) or 0
        payload_data["box_number"] = str(today_count + 1)
    payload = WeighingTransactionIn(**payload_data)
    result = ws.ingest_weighing_transaction(db, payload, source=ws.SOURCE_SIMULATION,
                                            user_name=user.full_name or user.username)
    conn = mi.get_or_create_connection(db)
    mi.mark_seen(db, conn)
    if result["ok"]:
        write_audit(db, user, "CREATE", "production_records", result["record"].id,
                    "Simulated weighing transaction (SIMULATION mode)")
    return {
        "simulation": True,
        "status": result["status"],
        "duplicate": result["duplicate"],
        "error": result["error"],
        "transaction": _serialize_txn(result["transaction"]),
        "record": _serialize_record(result["record"]) if result["record"] else None,
    }


# ===========================================================================
# Production Records  (/production/records…)
# NOTE: all static /records/... paths are defined BEFORE /records/{record_id}.
# ===========================================================================
@router.get("/records/summary", response_model=dict)
def records_summary(
    db: Annotated[Session, Depends(get_db)], _: CurrentUser,
    search: str = "", product_id: int | None = None, size: str = "", grade: str = "",
    date_from: str = "", date_to: str = "", sync_status: str = "", record_status: str = "",
    category: str = "", grade_type: str = "", variant: str = "",
):
    """Totals for the current filter set (box-wise report header).

    The flat totals cover every filtered row. ``ready`` / ``tare_missing`` split
    that population into rows with a computed net weight and rows still missing
    a tare/net. See ``note`` for why Gross - Tare need not equal Net.
    """
    stmt = _apply_filters(
        select(ProductionRecord),
        search=search, product_id=product_id, size=size, grade=grade,
        date_from=date_from, date_to=date_to, sync_status=sync_status,
        record_status=record_status, category=category, grade_type=grade_type,
        variant=variant,
    )
    rows = db.scalars(stmt).all()

    def _totals(subset) -> dict:
        return {
            "total_boxes": len(subset),
            "total_gross_weight": round(sum(float(r.gross_weight or 0) for r in subset), 3),
            "total_tare_weight": round(sum(float(r.tare_weight or 0) for r in subset), 3),
            "total_net_weight": round(sum(float(r.net_weight or 0) for r in subset), 3),
        }

    ready_rows = [r for r in rows if r.net_weight is not None]
    missing_rows = [r for r in rows if r.net_weight is None]
    # Tare Missing rows carry a real Gross but their tare/net columns are NULL,
    # so per the report contract their Tare and Net are reported as 0.
    missing_totals = _totals(missing_rows)
    missing_totals["total_tare_weight"] = 0
    missing_totals["total_net_weight"] = 0

    return {
        "total_boxes": len(rows),
        "total_gross_weight": round(sum(float(r.gross_weight or 0) for r in rows), 3),
        "total_tare_weight": round(sum(float(r.tare_weight or 0) for r in rows), 3),
        "total_net_weight": round(sum(float(r.net_weight or 0) for r in rows), 3),
        "tare_missing": missing_totals,
        # Backward-compatible scalar count (the breakdown's total_boxes). The
        # `tare_missing` key is preserved; its value is now the breakdown dict.
        "tare_missing_count": len(missing_rows),
        "synced": sum(1 for r in rows if r.inventory_sync_status == ws.SYNC_SYNCED),
        "sync_pending": sum(1 for r in rows if r.inventory_sync_status == ws.SYNC_PENDING),
        "sync_failed": sum(1 for r in rows if r.inventory_sync_status == ws.SYNC_FAILED),
        "ready": _totals(ready_rows),
        "note": (
            "Gross includes Tare Missing rows (their Gross is a real weight), "
            "while Tare and Net totals exclude NULL tare/net values. Therefore "
            "Gross - Tare may not equal Net; use the ready / tare_missing "
            "breakdown to reconcile the two populations."
        ),
    }


@router.get("/records/size-summary", response_model=dict)
def records_size_summary(
    db: Annotated[Session, Depends(get_db)], _: CurrentUser,
    product_id: int | None = None, date_from: str = "", date_to: str = "",
    category: str = "", grade_type: str = "", variant: str = "",
):
    """Size-wise production summary: Size, Total Boxes, Total Gross / Tare /
    Net Weight. Respects the same filters as the records list.

    Groups by the resolved film width (``film_width_mm``) when available, else
    falls back to the raw sticker size text.
    """
    stmt = _apply_filters(
        select(ProductionRecord),
        search="", product_id=product_id, size="", grade="",
        date_from=date_from, date_to=date_to, sync_status="", record_status="",
        category=category, grade_type=grade_type, variant=variant,
    )
    rows = db.scalars(stmt).all()

    buckets: dict[str, dict] = {}
    for r in rows:
        # Prefer the derived film width; otherwise keep the original size text.
        key = (str(r.film_width_mm) if r.film_width_mm is not None
               else (r.size or "(no size)"))
        b = buckets.setdefault(key, {
            "size": key, "total_boxes": 0, "total_gross_weight": 0.0,
            "total_tare_weight": 0.0, "total_net_weight": 0.0, "tare_missing": 0,
        })
        b["total_boxes"] += 1
        b["total_gross_weight"] += float(r.gross_weight or 0)
        b["total_tare_weight"] += float(r.tare_weight or 0)
        b["total_net_weight"] += float(r.net_weight or 0)
        if r.net_weight is None:
            b["tare_missing"] += 1

    def _order_key(label: str):
        # Numeric film widths first (in numeric order), then raw size text.
        try:
            return (0, float(label))
        except (TypeError, ValueError):
            return (1, str(label).lower())

    items = []
    for key in sorted(buckets, key=_order_key):
        b = buckets[key]
        items.append({
            "size": b["size"],
            "total_boxes": b["total_boxes"],
            "total_gross_weight": round(b["total_gross_weight"], 3),
            "total_tare_weight": round(b["total_tare_weight"], 3),
            "total_net_weight": round(b["total_net_weight"], 3),
            "tare_missing": b["tare_missing"],
        })
    return {
        "items": items,
        "totals": {
            "total_boxes": sum(i["total_boxes"] for i in items),
            "total_gross_weight": round(sum(i["total_gross_weight"] for i in items), 3),
            "total_tare_weight": round(sum(i["total_tare_weight"] for i in items), 3),
            "total_net_weight": round(sum(i["total_net_weight"] for i in items), 3),
            "tare_missing": sum(i["tare_missing"] for i in items),
        },
    }


@router.get("/records/daily-summary", response_model=dict)
def records_daily_summary(
    db: Annotated[Session, Depends(get_db)], _: CurrentUser,
    product_id: int | None = None, size: str = "", date_from: str = "", date_to: str = "",
    category: str = "", grade_type: str = "", variant: str = "",
):
    """Date-wise production summary: per production date — boxes, gross, tare,
    net weight (box-wise records; the weighing workflow). Respects the same
    filters as the records list."""
    stmt = _apply_filters(
        select(ProductionRecord),
        search="", product_id=product_id, size=size, grade="",
        date_from=date_from, date_to=date_to, sync_status="", record_status="",
        category=category, grade_type=grade_type, variant=variant,
    )
    rows = db.scalars(stmt).all()

    buckets: dict = {}
    for r in rows:
        key = r.production_date
        b = buckets.setdefault(key, {
            "total_boxes": 0, "total_gross_weight": 0.0,
            "total_tare_weight": 0.0, "total_net_weight": 0.0, "tare_missing": 0,
        })
        b["total_boxes"] += 1
        b["total_gross_weight"] += float(r.gross_weight or 0)
        b["total_tare_weight"] += float(r.tare_weight or 0)
        b["total_net_weight"] += float(r.net_weight or 0)
        if r.net_weight is None:
            b["tare_missing"] += 1

    items = [
        {
            "production_date": day,
            "total_boxes": buckets[day]["total_boxes"],
            "total_gross_weight": round(buckets[day]["total_gross_weight"], 3),
            "total_tare_weight": round(buckets[day]["total_tare_weight"], 3),
            "total_net_weight": round(buckets[day]["total_net_weight"], 3),
            "tare_missing": buckets[day]["tare_missing"],
        }
        # Most recent day first, matching the previous aggregate ordering.
        for day in sorted(buckets, key=lambda d: d or date.min, reverse=True)
    ]
    return {
        "items": items,
        "totals": {
            "total_boxes": sum(i["total_boxes"] for i in items),
            "total_gross_weight": round(sum(i["total_gross_weight"] for i in items), 3),
            "total_tare_weight": round(sum(i["total_tare_weight"] for i in items), 3),
            "total_net_weight": round(sum(i["total_net_weight"] for i in items), 3),
            "tare_missing": sum(i["tare_missing"] for i in items),
            "days": len(items),
        },
    }


@router.get("/records/grouped-summary", response_model=dict)
def records_grouped_summary(
    db: Annotated[Session, Depends(get_db)], _: CurrentUser,
    group_by: str = Query("category"),
):
    """Modern grouped totals (grade_type / category / variant / film_size /
    date) with READY / Tare Missing counts per bucket."""
    try:
        return ws.grouped_summary(db, group_by)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/records/sizes", response_model=dict)
def record_sizes(db: Annotated[Session, Depends(get_db)], _: CurrentUser):
    """Distinct sizes seen in records + configured tare sizes (filter dropdown)."""
    from_records = db.scalars(
        select(ProductionRecord.size).distinct().where(ProductionRecord.size != "")
    ).all()
    from_settings = db.scalars(
        select(TareWeightSetting.size).where(TareWeightSetting.is_active == True)  # noqa: E712
    ).all()
    seen: dict[str, str] = {}
    for s in [*from_settings, *from_records]:
        key = ws.normalize_size(s)
        if key and key not in seen:
            seen[key] = " ".join(s.split()).strip()
    return {"items": sorted(seen.values(), key=str.lower)}


@router.get("/records/report/csv")
def records_csv(
    db: Annotated[Session, Depends(get_db)], _: CurrentUser,
    search: str = "", product_id: int | None = None, size: str = "", grade: str = "",
    date_from: str = "", date_to: str = "", sync_status: str = "", record_status: str = "",
    category: str = "", grade_type: str = "", variant: str = "",
):
    """Box-wise production report as CSV (exports ALL filtered rows)."""
    stmt = _apply_filters(
        select(ProductionRecord),
        search=search, product_id=product_id, size=size, grade=grade,
        date_from=date_from, date_to=date_to, sync_status=sync_status,
        record_status=record_status, category=category, grade_type=grade_type,
        variant=variant,
    )
    rows = db.scalars(
        stmt.order_by(ProductionRecord.production_date.desc(), ProductionRecord.id.desc())
    ).all()
    headers = ["Production Date", "Weighed At (UTC)", "Weighing Date (IST)",
               "Weighing Time (IST)", "Weighing Source", "Box No", "Barcode", "Product", "Item Code",
               "Size", "Grade", "Grade Type", "Category", "Film Width", "Machine PLU",
               "Micron", "Gross Weight", "Tare Weight",
               "Net Weight", "Record Status", "Inventory Sync", "Remark", "Created At"]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for r in rows:
        display = _weighing_fields(r.weighed_at, r.weighed_at_source or "")
        writer.writerow([
            r.production_date,
            display["weighed_at"] or "",
            display["weighing_date"] or "", display["weighing_time"] or "",
            display["weighed_at_source"] or "",
            r.box_number, r.barcode or "",
            _display_product_name(r),
            r.product.item_code if r.product else "",
            r.size, r.grade,
            r.grade_type or "", r.category or "",
            r.film_width_mm if r.film_width_mm is not None else "",
            r.machine_plu_name or "",
            r.micron,
            r.gross_weight,
            r.tare_weight if r.tare_weight is not None else "",
            r.net_weight if r.net_weight is not None else "",
            "READY" if r.net_weight is not None else "TARE_MISSING",
            r.inventory_sync_status, r.remark or "",
            r.created_at,
        ])
    return StreamingResponse(
        io.BytesIO(buf.getvalue().encode("utf-8-sig")),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=production_records.csv"},
    )


@router.get("/records", response_model=dict)
def list_records(
    db: Annotated[Session, Depends(get_db)], _: CurrentUser,
    search: str = "", product_id: int | None = None, size: str = "", grade: str = "",
    date_from: str = "", date_to: str = "", sync_status: str = "", record_status: str = "",
    category: str = "", grade_type: str = "", variant: str = "",
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=500),
):
    """Box-wise production records (the packing-slip ledger)."""
    stmt = _apply_filters(
        select(ProductionRecord),
        search=search, product_id=product_id, size=size, grade=grade,
        date_from=date_from, date_to=date_to, sync_status=sync_status,
        record_status=record_status, category=category, grade_type=grade_type,
        variant=variant,
    )
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(
        stmt.order_by(ProductionRecord.production_date.desc(), ProductionRecord.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    return {"items": [_serialize_record(r) for r in rows],
            "total": total, "page": page, "page_size": page_size}


@router.post("/records", response_model=dict, status_code=status.HTTP_201_CREATED)
def create_record(body: WeighingTransactionIn, db: Annotated[Session, Depends(get_db)],
                  user: AllStaff):
    """Manual box entry — runs the same validated pipeline as machine data
    (source=MANUAL). 409 on duplicate, 400 on validation failure."""
    result = ws.ingest_weighing_transaction(db, body, source=ws.SOURCE_MANUAL,
                                            user_name=user.full_name or user.username)
    if not result["ok"]:
        code = (status.HTTP_409_CONFLICT if (result["duplicate"] or result.get("conflict"))
                else status.HTTP_400_BAD_REQUEST)
        raise HTTPException(status_code=code, detail=result["error"])
    record = result["record"]
    write_audit(db, user, "CREATE", "production_records", record.id,
                f"Production record box {record.box_number} ({_display_product_name(record)}, "
                f"net {record.net_weight if record.net_weight is not None else '—'} kg)")
    return _serialize_record(record)


@router.post("/records/recalculate-tare-missing", response_model=dict)
def recalculate_tare_missing_records(
    db: Annotated[Session, Depends(get_db)], user: ManagerOrAdmin,
    dry_run: bool = Query(True, description="Preview eligible records without updating"),
):
    """Recalculate only eligible historical Tare Missing records.

    Uses existing active tare settings and the original machine payload to
    derive a missing core size. Inventory posting remains exactly-once.
    """
    result = ws.recalculate_tare_missing(
        db, dry_run=dry_run, scope=ws.load_verified_historical_scope()
    )
    write_audit(
        db, user, "UPDATE", "production_records", None,
        f"Recalculate tare missing (dry_run={dry_run}, "
        f"scope={result['scope_count']}, eligible={result['eligible_count']})",
    )
    return result


@router.get("/records/recalculation-preview", response_model=dict)
def recalculation_preview(
    db: Annotated[Session, Depends(get_db)], _: CurrentUser,
    setting_id: int | None = Query(None, description="Scope detection to one active setting"),
):
    """READ-ONLY preview for the Approve & Recalculate workflow.

    No audit row, no record update, no inventory posting - the candidate
    selector only reads. Approval is a separate explicit admin action.
    """
    try:
        return ws.find_recalc_candidates(db, setting_id=setting_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/records/approve-recalculation", response_model=dict)
def approve_recalculation_endpoint(
    body: RecalculationApprovalIn,
    db: Annotated[Session, Depends(get_db)], user: ManagerOrAdmin,
):
    """Explicit admin approval of the reviewed preview (manager/admin only)."""
    user_name = user.full_name or user.username
    try:
        result = ws.approve_recalculation(
            db, record_ids=body.record_ids, setting_id=body.setting_id,
            user_name=user_name, preview_revision=body.preview_revision,
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    write_audit(
        db, user, "UPDATE", "production_records", None,
        f"Approve & Recalculate (setting={body.setting_id}, "
        f"processed={result['total_processed']}, "
        f"success={result['success_count']}, failed={result['failed_count']}, "
        f"skipped={result['skipped_count']})",
        changes={
            "setting_id": body.setting_id,
            "approved_by": user_name,
            "total_processed": result["total_processed"],
            "success_count": result["success_count"],
            "failed_count": result["failed_count"],
            "skipped_count": result["skipped_count"],
            "manual_review_required": result["manual_review_required"],
        },
        updated=result["success_count"], failed=result["failed_count"],
    )
    # Per-record traceability through the existing immutable audit trail.
    for entry in result.pop("audit_entries", []):
        audit = entry["audit"]
        result_text = audit["processing_result"]
        write_audit(
            db, user, "UPDATE", "production_records", entry["record_id"],
            f"Tare recalculation {result_text.lower()} for record "
            f"#{entry['record_id']} (setting {audit['tare_setting_id']})",
            changes=audit,
            updated=1 if result_text == "SUCCESS" else 0,
            failed=1 if result_text == "FAILED" else 0,
        )
    return result


@router.patch("/records/{record_id}", response_model=dict)
def update_record(
    record_id: int, body: ProductionRecordUpdate,
    db: Annotated[Session, Depends(get_db)], user: AllStaff,
):
    """Edit safe fields of a production record. Stock-affecting edits reverse
    and repost inventory exactly once via the service layer."""
    record = get_or_404(db, ProductionRecord, record_id)
    changes = body.model_dump(exclude_unset=True)
    try:
        record = ws.edit_production_record(
            db, record, changes, user.full_name or user.username
        )
    except (ws.BoxConflictError, ws.DuplicateTransactionError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    write_audit(db, user, "UPDATE", "production_records", record.id,
                f"Edited production record {record.id}", changes=changes)
    return _serialize_record(record)


@router.post("/records/{record_id}/manual-tare", response_model=dict)
def apply_manual_tare_to_record(
    record_id: int, body: ManualTareIn,
    db: Annotated[Session, Depends(get_db)], user: AllStaff,
):
    """Apply an operator-supplied tare to a single Tare Missing record,
    optionally saving it as a future tare setting."""
    record = get_or_404(db, ProductionRecord, record_id)
    try:
        record = ws.apply_manual_tare(
            db, record,
            tare_weight=body.tare_weight,
            save_for_future=body.save_for_future,
            notes=body.notes,
            user_name=user.full_name or user.username,
            grade_type=body.grade_type,
            category=body.category,
            film_width_mm=body.film_width_mm,
            core_size_mm=body.core_size_mm,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    write_audit(db, user, "UPDATE", "production_records", record.id,
                f"Manual tare {body.tare_weight:g} kg for record {record.id} "
                f"(save_for_future={body.save_for_future})")
    return _serialize_record(record)


@router.get("/records/{record_id}", response_model=dict)
def get_record(record_id: int, db: Annotated[Session, Depends(get_db)], _: CurrentUser):
    return _serialize_record(get_or_404(db, ProductionRecord, record_id))


@router.post("/records/{record_id}/retry-sync", response_model=dict)
def retry_record_sync(record_id: int, db: Annotated[Session, Depends(get_db)], user: AllStaff):
    """Retry tare resolution / inventory posting for a PENDING or FAILED record.

    Exactly-once: an already-synced record is returned unchanged; a record with
    an applied tare never re-reads the settings (historical protection).
    """
    record = get_or_404(db, ProductionRecord, record_id)
    record = ws.reprocess_record(db, record)
    write_audit(db, user, "UPDATE", "production_records", record.id,
                f"Retry sync — status {record.inventory_sync_status}")
    return _serialize_record(record)


@router.delete("/records/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_record(record_id: int, db: Annotated[Session, Depends(get_db)],
                  user: ManagerOrAdmin):
    """Delete a production record and reverse its stock effect (if posted).
    The originating weighing transaction is kept for audit."""
    record = get_or_404(db, ProductionRecord, record_id)
    ws.delete_record_and_reverse_stock(db, record)
    db.commit()
    write_audit(db, user, "DELETE", "production_records", record_id,
                f"Deleted production record box {record.box_number} (stock reversed)")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
