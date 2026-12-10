"""Kalika Enterprises ERP - FastAPI application entrypoint."""
import logging
import os
import time
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text

from .config import settings
from .logging_setup import configure_logging
from .database import Base, engine, check_db_health
from . import models  # noqa: F401  (register models)
from .routers import (
    auth, users, meta, customers, suppliers, products, plants, raw_materials,
    purchases, inventory, production, production_records, orders, dispatch, plans,
    dashboard, kaliflow, reports,
    requirements, salespersons, local_orders, bom, alerts,
    material_requirements, fulfilment, stock_flow, quotations, packaging_lists,
    employees, prns, activity_log, sales_prompts, standard_sizes,
)

_log_uploader = configure_logging()

# Schema additions create_all cannot apply to pre-existing tables (idempotent ALTER).
_COLUMN_MIGRATIONS = [
    ("raw_material_balances", "min_stock", "DOUBLE PRECISION"),
    ("raw_material_balances", "max_stock", "DOUBLE PRECISION"),
    ("sales_order_lines", "less", "DOUBLE PRECISION"),
    ("sales_order_lines", "item_code", "VARCHAR(120) DEFAULT ''"),
    ("sales_order_lines", "schedule_qty", "DOUBLE PRECISION"),
    ("sales_order_lines", "ask_till_date", "DOUBLE PRECISION"),
    ("sales_order_lines", "completion_pct", "DOUBLE PRECISION"),
    ("sales_order_lines", "balance_qty", "DOUBLE PRECISION"),
    ("sales_order_lines", "opening_stock", "DOUBLE PRECISION"),
    ("sales_order_lines", "uom", "VARCHAR(30) DEFAULT ''"),
    ("sales_orders", "customer_name", "VARCHAR(255)"),
    ("sales_orders", "customer_contact", "VARCHAR(60) DEFAULT ''"),
    ("sales_orders", "customer_email", "VARCHAR(160) DEFAULT ''"),
    ("sales_orders", "local_order_type", "VARCHAR(20) DEFAULT 'TRADING'"),
    ("sales_orders", "so_no", "VARCHAR(120)"),
    ("purchase_orders", "supplier_name", "VARCHAR(255)"),
    ("purchase_orders", "supplier_address", "TEXT DEFAULT ''"),
    ("purchase_orders", "supplier_email", "VARCHAR(160) DEFAULT ''"),
    ("purchase_orders", "po_type", "VARCHAR(20) DEFAULT 'regular'"),
    ("purchase_orders", "valid_until", "DATE"),
    ("purchase_order_lines", "make", "VARCHAR(120) DEFAULT ''"),
    ("purchase_order_lines", "item_code", "VARCHAR(120)"),
    ("stock_transfers", "customer_name", "VARCHAR(255)"),
    ("customer_dispatches", "customer_name", "VARCHAR(255)"),
    ("bill_of_materials", "bom_id", "INTEGER"),
    ("plans", "sales_order_id", "INTEGER"),
    ("purchase_order_lines", "uom", "VARCHAR(30) DEFAULT ''"),
    ("purchase_order_lines", "tax_percent", "DOUBLE PRECISION"),
    ("purchase_order_lines", "discount_percent", "DOUBLE PRECISION"),
    ("email_logs", "quotation_id", "INTEGER"),
    ("email_logs", "cc", "VARCHAR(500) DEFAULT ''"),
    ("production_orders", "sales_order_line_id", "INTEGER"),
    ("packaging_lists", "less_default", "DOUBLE PRECISION DEFAULT 0"),
    ("employees", "aadhaar_number", "VARCHAR(20) DEFAULT ''"),
    ("employees", "pan_number", "VARCHAR(20) DEFAULT ''"),
    ("employees", "bank_account_number", "VARCHAR(40) DEFAULT ''"),
    ("employees", "ifsc_code", "VARCHAR(20) DEFAULT ''"),
    ("employees", "bank_name", "VARCHAR(160) DEFAULT ''"),
    ("employees", "branch_name", "VARCHAR(160) DEFAULT ''"),
    ("employees", "pf_applicable", "VARCHAR(30) DEFAULT ''"),
    ("employees", "uan", "VARCHAR(20) DEFAULT ''"),
    ("employees", "pf_member_id", "VARCHAR(60) DEFAULT ''"),
    ("employees", "pf_joining_date", "DATE"),
    ("employees", "pf_exit_date", "DATE"),
    ("employees", "previous_pf_membership", "VARCHAR(20) DEFAULT ''"),
    ("employees", "esic_applicable", "VARCHAR(30) DEFAULT ''"),
    ("employees", "esic_ip_number", "VARCHAR(30) DEFAULT ''"),
    ("employees", "esic_joining_date", "DATE"),
    ("employees", "esic_exit_date", "DATE"),
    ("employees", "esic_registration_status", "VARCHAR(30) DEFAULT ''"),
    ("employees", "verification_status", "VARCHAR(30) DEFAULT ''"),
    ("employees", "verified_by", "VARCHAR(160) DEFAULT ''"),
    ("employees", "verification_date", "DATE"),
    ("employees", "remarks", "VARCHAR(500) DEFAULT ''"),
    ("employees", "supporting_document_ref", "VARCHAR(255) DEFAULT ''"),
    ("employees", "job_leave_date", "DATE"),
    ("prns", "company_name", "VARCHAR(160) DEFAULT ''"),
    ("prns", "department_head", "VARCHAR(160) DEFAULT ''"),
    ("prns", "checked_by_name", "VARCHAR(160) DEFAULT ''"),
    ("prns", "purchase_remarks", "TEXT DEFAULT ''"),
    ("prn_lines", "stock_override", "DOUBLE PRECISION"),
    ("prn_lines", "stock_overridden_by_name", "VARCHAR(160) DEFAULT ''"),
    ("prn_lines", "stock_overridden_at", "TIMESTAMP"),
    ("purchase_orders", "prn_id", "INTEGER"),
    ("purchase_orders", "idempotency_key", "VARCHAR(80)"),
    ("purchase_order_lines", "prn_line_id", "INTEGER"),
    ("prn_lines", "plant_id", "INTEGER"),
    ("prns", "prn_type", "VARCHAR(20) DEFAULT 'DIRECT'"),
    ("prns", "issued_by_id", "INTEGER"),
    ("prns", "issued_by_name", "VARCHAR(160) DEFAULT ''"),
    ("prns", "issued_at", "TIMESTAMP"),
    ("sales_orders", "transport_name", "VARCHAR(160) DEFAULT ''"),
    ("quotations", "payment_days", "INTEGER"),
    ("audit_logs", "changes", "TEXT DEFAULT ''"),
    ("audit_logs", "created_count", "INTEGER DEFAULT 0"),
    ("audit_logs", "updated_count", "INTEGER DEFAULT 0"),
    ("audit_logs", "failed_count", "INTEGER DEFAULT 0"),
    ("dispatch_lines", "schedule_qty", "DOUBLE PRECISION"),
    ("users", "failed_login_count", "INTEGER DEFAULT 0"),
    ("users", "locked_until", "TIMESTAMP"),
    ("users", "last_login_at", "TIMESTAMP"),
    ("users", "last_login_ip", "VARCHAR(64) DEFAULT ''"),
    ("users", "auth_provider", "VARCHAR(20) DEFAULT 'password'"),
    ("users", "sso_subject", "VARCHAR(255)"),
    ("users", "password_changed_at", "TIMESTAMP"),
]

# Internal stock locations seeded as Plants (Main Store = plant_id NULL).
_LOCATION_PLANTS = ["Dispatch", "Production"]


def _ensure_columns() -> None:
    with engine.begin() as conn:
        for table, column, ddl in _COLUMN_MIGRATIONS:
            conn.execute(
                text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {ddl}")
            )
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_users_sso_subject ON users (sso_subject)"))
        # Backfill derived fields ONLY where never computed (idempotent); existing
        # historical values are left untouched.
        conn.execute(text(
            "UPDATE raw_material_balances "
            "SET balance_qty = ROUND(CAST(COALESCE(schedule_qty, 0) - COALESCE(inward_qty, 0) AS NUMERIC), 4), "
            "    completion_pct = CASE WHEN COALESCE(schedule_qty, 0) <> 0 "
            "         THEN ROUND(CAST(COALESCE(inward_qty, 0) / COALESCE(schedule_qty, 0) AS NUMERIC), 4) ELSE 0 END "
            "WHERE schedule_qty IS NOT NULL AND balance_qty IS NULL"
        ))


def _ensure_product_legacy_defaults() -> None:
    """Give legacy products columns a default so ORM inserts can omit them.

    Some deployed databases carry extra NOT NULL columns (barcode, qr_data, …)
    that the current Product model does not map. Without a default, creating a
    product lazily (e.g. receiving an unmatched PO line) fails on INSERT.
    Only existing columns are touched; fresh databases are unaffected.
    """
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        existing = {row[0] for row in conn.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'products'"
        ))}
        for column in ("barcode", "barcode_format", "qr_data", "weight_uom", "hsn_code"):
            if column in existing:
                conn.execute(text(
                    f"ALTER TABLE products ALTER COLUMN {column} SET DEFAULT ''"
                ))


def _ensure_prn_po_indexes() -> None:
    """Additive indexes for the PRN↔PO link (idempotent).

    The idempotency-key unique index is PARTIAL (WHERE NOT NULL) so the many
    NULL keys of normal POs never collide. Postgres-only; SQLite (tests) builds
    no index beyond the model's plain ones.
    """
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_purchase_orders_prn_id "
            "ON purchase_orders (prn_id)"))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_purchase_order_lines_prn_line_id "
            "ON purchase_order_lines (prn_line_id)"))
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_purchase_orders_idempotency_key "
            "ON purchase_orders (idempotency_key) WHERE idempotency_key IS NOT NULL"))


def _ensure_order_status_enum() -> None:
    """Add the manual 'Production Completed' value to the sales_orders.status
    enum type.

    Local Order status is user-controlled; 'Production Completed' is the manual
    gate between production and dispatch. create_all cannot alter an existing
    Postgres enum, so add the value idempotently (additive; no data touched).
    No-op on non-Postgres engines (SQLite stores enums as VARCHAR).
    """
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        type_name = conn.execute(text(
            "SELECT t.typname FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_type t ON t.oid = a.atttypid "
            "WHERE c.relname = 'sales_orders' AND a.attname = 'status'"
        )).scalar()
        if not type_name:
            return
        present = conn.execute(text(
            "SELECT 1 FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
            "WHERE t.typname = :t AND e.enumlabel = :v"
        ), {"t": type_name, "v": "production_completed"}).scalar()
    if present:
        return
    # ADD VALUE cannot run inside a transaction block on older Postgres —
    # use an autocommit connection.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f'ALTER TYPE "{type_name}" ADD VALUE \'production_completed\''))
        conn.execute(text(f'ALTER TYPE "{type_name}" ADD VALUE \'partially_dispatched\''))
        conn.execute(text(f'ALTER TYPE "{type_name}" ADD VALUE \'ready_for_dispatch\''))
        conn.execute(text(f'ALTER TYPE "{type_name}" ADD VALUE \'purchase_required\''))


def _ensure_email_type_enum() -> None:
    """Add the Quotation value to the email_logs.email_type enum.

    create_all cannot alter an existing Postgres enum, so add the value
    idempotently (additive; no data touched). No-op on non-Postgres engines.
    """
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        type_name = conn.execute(text(
            "SELECT t.typname FROM pg_attribute a "
            "JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_type t ON t.oid = a.atttypid "
            "WHERE c.relname = 'email_logs' AND a.attname = 'email_type'"
        )).scalar()
        if not type_name:
            return
        present = conn.execute(text(
            "SELECT 1 FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
            "WHERE t.typname = :t AND e.enumlabel = :v"
        ), {"t": type_name, "v": "quotation"}).scalar()
    if present:
        return
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text(f'ALTER TYPE "{type_name}" ADD VALUE \'quotation\''))


def _ensure_number_indexes() -> None:
    """SO Number (sales_orders.order_no) and PO Number (purchase_orders.po_number)
    are manual business-document references, not system-generated unique keys.
    The database internal ID (primary key) remains the unique identifier. This
    idempotent migration drops any prior UNIQUE constraint/index on those two
    reference columns and recreates them as ordinary (non-unique) search indexes
    so the same document number may legitimately repeat across business contexts.
    No business data is touched and no other schema is modified."""
    with engine.begin() as conn:
        conn.execute(text("""
            DO $$
            DECLARE r RECORD;
            BEGIN
                FOR r IN
                    SELECT t.relname AS tbl, con.conname AS cname
                    FROM pg_constraint con
                    JOIN pg_class t ON t.oid = con.conrelid
                    JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(con.conkey)
                    WHERE t.relname IN ('sales_orders', 'purchase_orders')
                      AND con.contype = 'u'
                      AND a.attname IN ('order_no', 'po_number')
                LOOP
                    EXECUTE format('ALTER TABLE %I DROP CONSTRAINT %I', r.tbl, r.cname);
                END LOOP;
                FOR r IN
                    SELECT indexname AS iname
                    FROM pg_indexes
                    WHERE tablename IN ('sales_orders', 'purchase_orders')
                      AND indexdef ILIKE '%UNIQUE%'
                      AND (indexdef ILIKE '%(order_no)%' OR indexdef ILIKE '%(po_number)%')
                LOOP
                    EXECUTE format('DROP INDEX IF EXISTS %I', r.iname);
                END LOOP;
            END $$;
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_sales_orders_order_no ON sales_orders (order_no)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_purchase_orders_po_number ON purchase_orders (po_number)"
        ))


def _ensure_inventory_unique() -> None:
    """C3: guarantee ONE inventory row per (product_id, plant_id), including the
    NULL plant (Main Store) case.

    The existing uq_inventory_product_plant index covers only non-NULL
    plant_ids (Postgres treats NULLs as distinct values), so a Main-Store row
    could silently be duplicated. This idempotent, additive migration first
    PRE-CHECKS the live data: if any duplicate Main-Store row already exists the
    index is NOT created and the duplicates are logged for manual resolution
    (never guessed / never merged). Otherwise a partial unique index enforces
    the invariant going forward. No business data is touched."""
    with engine.begin() as conn:
        dups = conn.execute(text("""
            SELECT product_id, COUNT(*) AS n
            FROM inventory
            WHERE plant_id IS NULL
            GROUP BY product_id
            HAVING COUNT(*) > 1
            ORDER BY product_id
        """)).fetchall()
        if dups:
            log.error(
                "Inventory uniqueness NOT enforced: %d Main-Store product(s) already have "
                "duplicate rows (product_ids: %s). Resolve them first, then re-run.",
                len(dups), [r[0] for r in dups])
            return
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_inventory_product_main "
            "ON inventory (product_id) WHERE plant_id IS NULL"
        ))


def _ensure_locations() -> None:
    """Idempotent seed of internal stock locations as Plants
    (Dispatch, Production). Main Store stays plant_id NULL. Never duplicates."""
    from .database import SessionLocal
    from .models import Plant
    with SessionLocal() as session:
        added = 0
        for name in _LOCATION_PLANTS:
            exists = session.scalar(select(Plant.id).where(Plant.name == name))
            if not exists:
                session.add(Plant(name=name, code=name.upper(),
                                  description="Internal stock location"))
                added += 1
        session.commit()
        if added:
            log.info("Seeded internal locations: %s", _LOCATION_PLANTS)


def _ensure_production_record_indexes() -> None:
    """Exactly-once stock posting guard for box-wise Production Records.

    Partial unique index: one stock_movements row per production record
    (ref_type='production_record', ref_id=record.id). Additive and idempotent;
    no existing movement rows use this ref_type, so no data is touched.
    Postgres-only (SQLite tests rely on the service-level adopt-on-retry guard).
    """
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_stock_movements_production_record "
            "ON stock_movements (ref_type, ref_id) WHERE ref_type = 'production_record'"))


def _ensure_quotation_description_text() -> None:
    """Widen quotation_lines.description to TEXT so long product descriptions
    are supported. Safe, additive, idempotent (ALTER TYPE to the same/wider type
    preserves all existing data). Postgres-only; SQLite does not enforce varchar
    lengths and new DBs get the correct schema from the model.
    """
    if engine.dialect.name != "postgresql":
        return
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE quotation_lines ALTER COLUMN description TYPE TEXT"
        ))


def _backfill_dispatch_line_schedules() -> None:
    """Derive product-wise schedule_qty for existing dispatch lines (idempotent).

    Mapping rules (reliable only):
      - line.sales_order_line_id -> that order line's schedule (schedule_qty ?? quantity)
      - else order-linked dispatch + product match -> sum of matching order lines' schedule
    Unmappable lines (manual, no order) keep NULL — preserved for review.

    Order-linked dispatches whose lines are ALL mapped get their header
    schedule/completion/balance/status recomputed from the line schedules.
    Manual dispatches and partially-mapped dispatches are left untouched.
    """
    from .database import SessionLocal
    from .models import Dispatch, DispatchLine, SalesOrderLine, DispatchStatus
    from .services.dispatch_calc import order_line_schedule

    stats = {"mapped": 0, "unmapped": 0, "headers_recomputed": 0, "total_null": 0}
    with SessionLocal() as db:
        lines = db.scalars(select(DispatchLine).where(DispatchLine.schedule_qty.is_(None))).all()
        if not lines:
            log.info("DispatchLine.schedule_qty backfill: no NULL rows")
            return
        stats["total_null"] = len(lines)
        for ln in lines:
            sched = None
            if ln.sales_order_line_id:
                sol = db.get(SalesOrderLine, ln.sales_order_line_id)
                if sol is not None:
                    sched = order_line_schedule(sol)
            if sched is None:
                d = db.get(Dispatch, ln.dispatch_id)
                if d and d.sales_order_id and ln.product_id:
                    sols = db.scalars(
                        select(SalesOrderLine).where(
                            SalesOrderLine.order_id == d.sales_order_id,
                            SalesOrderLine.product_id == ln.product_id,
                        ).order_by(SalesOrderLine.id)
                    ).all()
                    if sols:
                        sched = sum((order_line_schedule(s) or 0.0) for s in sols)
            if sched is None or sched <= 0:
                # Truly unmappable/manual lines: leave NULL for manual review
                stats["unmapped"] += 1
                continue
            ln.schedule_qty = float(sched)
            stats["mapped"] += 1
        db.flush()
        # Recompute headers only for order-linked dispatches with every line mapped
        d_ids = {ln.dispatch_id for ln in lines}
        for did in d_ids:
            d = db.get(Dispatch, did)
            if d is None or not d.sales_order_id:
                continue
            if not d.lines:
                continue
            if not all((getattr(l, "schedule_qty", None) is not None) for l in d.lines):
                continue
            d.schedule_qty = float(sum(float(l.schedule_qty or 0) for l in d.lines))
            d.dispatched_qty = float(sum(float(l.quantity or 0) for l in d.lines))
            if d.schedule_qty:
                d.completion_pct = round(d.dispatched_qty / d.schedule_qty, 4)
                d.balance_qty = d.schedule_qty - d.dispatched_qty
            else:
                d.completion_pct = 0.0
                d.balance_qty = 0.0
            if d.schedule_qty > 0 and d.dispatched_qty >= d.schedule_qty - 1e-9:
                d.status = DispatchStatus.completed
            elif d.dispatched_qty > 0:
                d.status = DispatchStatus.partial
            else:
                d.status = DispatchStatus.pending
            stats["headers_recomputed"] += 1
        db.commit()
    log.warning("DispatchLine.schedule_qty backfill: %s", stats)


log = logging.getLogger("kalika")

app = FastAPI(
    title="Kalika Enterprises ERP",
    description="Manufacturing + B2B trading ERP for Kalika Enterprises.",
    version="1.0.0",
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
)

# CORS — production origins come from settings/env; localhost only in DEBUG.
_extra_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
_local_origins = ["http://localhost:5173", "http://127.0.0.1:5173"] if settings.DEBUG else []
_cors = list({*settings.CORS_ORIGINS, *_extra_origins, *_local_origins})
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)


@app.middleware("http")
async def upload_size_guard(request: Request, call_next):
    """Reject oversized multipart uploads before they are read into memory."""
    if request.method in ("POST", "PUT", "PATCH"):
        length = request.headers.get("content-length")
        if length:
            try:
                if int(length) > settings.UPLOAD_MAX_BYTES:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "Uploaded file is too large"},
                    )
            except ValueError:
                pass
    return await call_next(request)


def _infer_request_intent(method: str, path: str) -> str:
    verb = method.upper()
    if verb == "GET":
        if path.startswith("/dashboard") or path.endswith("/status") or path == "/health":
            return "MONITOR"
        if path.startswith("/reports") or path.startswith("/activity-log"):
            return "EXPORT"
        return "READ"
    if verb in ("POST", "PUT", "PATCH"):
        if path.startswith("/auth"):
            return "AUTHORIZE"
        if path.startswith("/production/machine"):
            return "INTEGRATE"
        if path.startswith("/alerts"):
            return "RESPOND"
        return "EXECUTE"
    if verb == "DELETE":
        return "REMOVE"
    return verb


@app.middleware("http")
async def durable_request_logging(request: Request, call_next):
    if request.url.path.startswith("/assets/"):
        return await call_next(request)
    started = time.perf_counter()
    request_id = request.headers.get("x-request-id") or uuid4().hex[:12]
    response = None
    user = getattr(request.state, "user", None)
    user_id = str(getattr(user, "id", "") or "")
    user_role = str(getattr(getattr(user, "role", None), "value", "") or "")
    extra = {
        "event": "http.request",
        "component": "http",
        "request_id": request_id,
        "http_method": request.method,
        "http_path": request.url.path,
        "user_id": user_id,
        "user_role": user_role,
        "medium": "HTTP_API",
        "intent": _infer_request_intent(request.method, request.url.path),
        "user_class": user_role or "anonymous",
    }
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response
    except Exception as exc:
        extra.update({
            "event": "http.request.failed",
            "http_status": 500,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            "error_code": type(exc).__name__,
            "error_message": str(exc)[:500],
        })
        log.exception("http.request.failed", extra=extra)
        raise
    finally:
        if response is not None:
            extra["http_status"] = response.status_code
            extra["duration_ms"] = round((time.perf_counter() - started) * 1000, 2)
            log.info("http.request", extra=extra)


@app.on_event("startup")
def on_startup():
    if not settings.DEBUG and settings.JWT_SECRET == "change-me-in-production":
        raise RuntimeError("JWT_SECRET must be set to a strong value outside DEBUG mode")
    _log_uploader.start()
    log.info("Kalika ERP v%s starting …", settings.APP_VERSION)
    if _FRONTEND_DIST is not None:
        log.info("Frontend dist resolved to: %s", _FRONTEND_DIST)
    else:
        log.warning("Frontend dist not found; SPA refresh may not work.")
    try:
        host = settings.database_url.split("@")[-1].split("?")[0] if "@" in settings.database_url else "local"
        log.info("Database target: %s", host)
    except Exception:
        pass
    # create_all is idempotent; non-fatal so the container starts even if the
    # DB is briefly unreachable (health endpoint reports real status).
    try:
        Base.metadata.create_all(bind=engine)
        log.info("Schema verified / tables created.")
    except Exception as exc:
        log.error("create_all failed (recoverable): %s", exc)
    # Existing databases were created before min/max stock existed; add columns
    # idempotently (fresh DBs already have them via the model).
    try:
        _ensure_columns()
        log.info("Column migrations applied.")
    except Exception as exc:
        log.error("column migration failed (recoverable): %s", exc)
    # Standard Size Master: one-time seed from the bundled workbook. A master
    # that already has records is never touched (idempotent, no duplicates).
    try:
        from .database import SessionLocal
        from .services.standard_sizes import seed_standard_sizes
        with SessionLocal() as s:
            result = seed_standard_sizes(s)
        log.info("Standard size seed: %s", result)
    except Exception as exc:
        log.error("standard size seed failed (recoverable): %s", exc)
    # Legacy NOT NULL product columns must have defaults for lazy product creation.
    try:
        _ensure_product_legacy_defaults()
    except Exception as exc:
        log.error("product legacy default migration failed (recoverable): %s", exc)
    # Additive indexes + idempotency unique index for the PRN↔PO link.
    try:
        _ensure_prn_po_indexes()
    except Exception as exc:
        log.error("PRN/PO index migration failed (recoverable): %s", exc)
    # Manual 'Production Completed' Local Order status (existing Postgres enum).
    try:
        _ensure_order_status_enum()
    except Exception as exc:
        log.error("order-status enum migration failed (recoverable): %s", exc)
    # Add Quotation email type to the EmailType enum (existing Postgres enum).
    try:
        _ensure_email_type_enum()
    except Exception as exc:
        log.error("email-type enum migration failed (recoverable): %s", exc)
    # SO/PO numbers became manual business references; drop the legacy UNIQUE
    # indexes on them (idempotent, data untouched). Recreated as plain indexes.
    try:
        _ensure_number_indexes()
        log.info("SO/PO number unique indexes released.")
    except Exception as exc:
        log.error("SO/PO number index migration failed (recoverable): %s", exc)
    # Internal stock locations (Dispatch, Production) — idempotent seed.
    try:
        _ensure_locations()
        log.info("Internal locations ensured.")
    except Exception as exc:
        log.error("location seed failed (recoverable): %s", exc)
    # Product-wise dispatch schedules (DispatchLine.schedule_qty) — backfill
    # existing rows idempotently; never drop/truncate/reset data.
    try:
        _backfill_dispatch_line_schedules()
    except Exception as exc:
        log.error("dispatch line schedule backfill failed (recoverable): %s", exc)
    # C3: one inventory row per (product_id, plant_id) incl. Main Store (NULL
    # plant) — duplicate PRE-CHECKED; additive + idempotent, no data touched.
    try:
        _ensure_inventory_unique()
        log.info("Inventory uniqueness for Main Store enforced.")
    except Exception as exc:
        log.error("inventory uniqueness migration failed (recoverable): %s", exc)
    try:
        from .database import SessionLocal
        from .services.kaliflow_assets import reconcile_assets
        with SessionLocal() as s:
            if reconcile_assets(s):
                log.info("Kaliflow asset paths reconciled.")
    except Exception as exc:
        log.error("Kaliflow asset reconcile failed (recoverable): %s", exc)
    # Production Records: exactly-once stock posting guard (partial unique
    # index on stock_movements for ref_type='production_record'). Additive.
    try:
        _ensure_production_record_indexes()
    except Exception as exc:
        log.error("production record index migration failed (recoverable): %s", exc)
    # Quotation line descriptions: widen to TEXT to support long descriptions
    # (additive, idempotent, preserves existing data).
    try:
        _ensure_quotation_description_text()
    except Exception as exc:
        log.error("quotation description migration failed (recoverable): %s", exc)
    # Reconcile purchase/production shortage requirements + alerts on boot so
    # the Alert Centre is current even for data imported or changed outside the
    # API. Dedupe-safe and non-fatal (best-effort).
    try:
        from .database import SessionLocal
        from .services.business import sync_purchase_shortages
        with SessionLocal() as s:
            r = sync_purchase_shortages(s)
            log.info("Purchase shortage sync on startup: %s", r)
    except Exception as exc:
        log.error("startup shortage sync failed (recoverable): %s", exc)
    # Galaxy BS44 TCP receiver. Opt-in: it opens ONLY when the environment flag
    # is enabled AND the saved Machine Integration connection type is TCP_IP.
    # A manager can also start it explicitly from the Machine Integration API.
    try:
        from .database import SessionLocal
        from .services import weighing_tcp
        with SessionLocal() as s:
            machine_conn = s.scalar(
                select(models.MachineConnection)
                .order_by(models.MachineConnection.id).limit(1)
            )
        if settings.WEIGHING_TCP_ENABLED and machine_conn is not None \
                and machine_conn.connection_type == "TCP_IP":
            state = weighing_tcp.weighing_tcp_receiver.start()
            log.info("Weighing TCP receiver started: %s:%s", state["host"], state["port"])
        else:
            log.info(
                "Weighing TCP receiver not started (enabled=%s, connection_type=%s)",
                settings.WEIGHING_TCP_ENABLED,
                machine_conn.connection_type if machine_conn else "NONE",
            )
    except Exception as exc:
        log.error("weighing TCP receiver startup failed (recoverable): %s", exc)


@app.on_event("shutdown")
def on_shutdown_tcp():
    try:
        from .services import weighing_tcp
        weighing_tcp.weighing_tcp_receiver.stop()
    except Exception as exc:
        log.error("weighing TCP receiver shutdown failed (recoverable): %s", exc)


@app.on_event("shutdown")
def on_shutdown_logging():
    _log_uploader.stop()
    log.info("Kalika ERP logging stopped.")


@app.get("/", include_in_schema=False)
def root():
    if _FRONTEND_DIST is not None and _FRONTEND_DIST.exists():
        return _serve_frontend("")
    return RedirectResponse(url="/docs")


@app.get("/health", tags=["meta"])
def health():
    db = check_db_health()
    return {
        "status": "ok" if db["status"] == "ok" else "degraded",
        "app": "kalika-erp",
        "version": settings.APP_VERSION,
        "database": db,
    }


app.include_router(auth.router)
app.include_router(users.router)
app.include_router(meta.router)
app.include_router(customers.router)
app.include_router(suppliers.router)
app.include_router(products.router)
app.include_router(plants.router)
app.include_router(raw_materials.router)
app.include_router(purchases.router)
app.include_router(inventory.router)
# production_records shares the /production prefix and MUST be registered first
# so its static paths (/records, /settings/…, /machine/…) are matched before the
# existing /production/{order_id} int-parameter routes.
app.include_router(production_records.router)
app.include_router(production.router)
app.include_router(orders.router)
app.include_router(dispatch.router)
app.include_router(plans.router)
app.include_router(dashboard.router)
app.include_router(kaliflow.router)
app.include_router(sales_prompts.router)
app.include_router(reports.router)
app.include_router(requirements.router)
app.include_router(salespersons.router)
app.include_router(local_orders.router)
app.include_router(quotations.router)
app.include_router(bom.router)
app.include_router(alerts.router)
app.include_router(material_requirements.router)
app.include_router(fulfilment.router)
app.include_router(stock_flow.locations_router)
app.include_router(stock_flow.transfer_router)
app.include_router(stock_flow.dispatch_router)
app.include_router(packaging_lists.router)
app.include_router(employees.router)
app.include_router(prns.router)
app.include_router(activity_log.router)
app.include_router(standard_sizes.router)


# Serve the built React app in production mode (frontend/dist mounted next to backend).
def _resolve_frontend_dist() -> Path | None:
    """Locate the built frontend dist folder. Tries several common layouts so
    SPA refresh works regardless of how the container is started."""
    candidates = [
        Path(__file__).resolve().parent.parent / "frontend" / "dist",
        # Local dev: backend/app/main.py -> repo root/frontend/dist
        Path(__file__).resolve().parent.parent.parent / "frontend" / "dist",
        Path.cwd() / "frontend" / "dist",
        Path("/app") / "frontend" / "dist",
        Path("/workspace") / "frontend" / "dist",
    ]
    for p in candidates:
        if (p / "index.html").is_file():
            return p
    return None


_FRONTEND_DIST = _resolve_frontend_dist()


def _serve_frontend(path: str):
    if _FRONTEND_DIST is None:
        return RedirectResponse(url="/docs")
    index = _FRONTEND_DIST / "index.html"
    if not index.exists():
        return RedirectResponse(url="/docs")
    target = (_FRONTEND_DIST / path).resolve()
    if not target.is_relative_to(_FRONTEND_DIST.resolve()):
        return FileResponse(index)
    if target.is_file():
        return FileResponse(target)
    return FileResponse(index)


@app.middleware("http")
async def spa_html_navigation(request: Request, call_next):
    """Serve the SPA for real browser navigations.

    API routers (e.g. /production, /orders, /local-orders) are registered
    before the SPA catch-all, so a hard refresh on a page URL would otherwise
    hit an authenticated API route and return 401 {"detail":"Not authenticated"}.
    Browser navigations send Accept: text/html; API calls from the SPA send
    Accept: application/json. To stay robust against any Accept-header quirks,
    we let the request reach the router first and only serve index.html when the
    router responds with 401 or 404.
    """
    accept = request.headers.get("accept", "")
    path = request.url.path
    if (
        request.method == "GET"
        and _FRONTEND_DIST is not None
        and path not in ("/", "/health", "/docs", "/redoc", "/openapi.json")
        and not path.startswith("/assets/")
    ):
        response = await call_next(request)
        content_type = response.headers.get("content-type", "")
        # Browser navigations ask for HTML. If the router treated the URL as an
        # authenticated API call and returned 401/404/JSON, serve the SPA instead.
        if response.status_code in (401, 404) and "text/html" in accept:
            index = _FRONTEND_DIST / "index.html"
            if index.exists():
                log.info("SPA fallback for %s (status %s)", path, response.status_code)
                return FileResponse(index)
        if "text/html" in accept and "application/json" in content_type:
            index = _FRONTEND_DIST / "index.html"
            if index.exists():
                log.info("SPA fallback for %s (JSON response to HTML request)", path)
                return FileResponse(index)
        return response
    return await call_next(request)


@app.middleware("http")
async def cache_control_headers(request: Request, call_next):
    """Prevent browsers from caching API responses as if they were HTML.

    SPA routes and API routes share the same origin and often the same URL
    prefix (e.g. /quotations). Without explicit cache headers, an old HTML
    fallback response can be served from the browser cache for a later JSON
    API call, causing `.filter is not a function` runtime errors. Static
    assets are excluded so JS/CSS files remain cacheable.
    """
    response = await call_next(request)
    path = request.url.path
    if not path.startswith("/assets/"):
        response.headers["Cache-Control"] = (
            "no-store, no-cache, must-revalidate, max-age=0"
        )
        response.headers["Pragma"] = "no-cache"
    return response


if _FRONTEND_DIST is not None:
    app.mount("/assets", StaticFiles(directory=_FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        return _serve_frontend(full_path)
