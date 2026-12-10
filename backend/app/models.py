"""SQLAlchemy models for the Kalika Enterprises ERP.

Schema designed from the actual Excel source (Kalika_inventory/Daily Report Aug-26.xlsx):
Supplier -> Purchase -> RawMaterial -> Store -> Production -> Finished Product -> Order -> Dispatch -> Completed.
"""
from __future__ import annotations

import enum
from datetime import date, datetime

from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, Enum, Float, ForeignKey, Index,
    Integer, Numeric, String, Text, UniqueConstraint, event, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


class UserRole(str, enum.Enum):
    admin = "admin"
    manager = "manager"
    store = "store"
    production = "production"
    dispatch = "dispatch"
    viewer = "viewer"


class ProductCategory(str, enum.Enum):
    raw_material = "raw_material"
    finished = "finished"
    store = "store"
    trading = "trading"


class ProductSourceType(str, enum.Enum):
    manufactured = "MANUFACTURED"
    trading = "TRADING"
    mixed = "MIXED"
    unknown = "UNKNOWN"


class OrderType(str, enum.Enum):
    oem = "OEM"
    trading = "TRADING"
    manufacturing = "MANUFACTURING"
    local = "LOCAL"


class ConfirmationStatus(str, enum.Enum):
    confirmed = "CONFIRMED"
    needs_business_confirmation = "NEEDS_BUSINESS_CONFIRMATION"


class OrderStatus(str, enum.Enum):
    new = "New"
    confirmed = "Confirmed"
    in_production = "In Production"
    production_in_process = "Production In Process"
    production_completed = "Production Completed"
    ready = "Ready"
    dispatched = "Dispatched"
    completed = "Completed"
    cancelled = "Cancelled"
    partially_dispatched = "Partially Dispatched"
    ready_for_dispatch = "Ready for Dispatch"
    purchase_required = "Purchase / Stock Required"


class ProductionStatus(str, enum.Enum):
    planned = "Planned"
    in_production = "In Production"
    completed = "Completed"
    cancelled = "Cancelled"


class DispatchStatus(str, enum.Enum):
    pending = "Pending"
    in_transit = "In Transit"
    delivered = "Delivered"
    partial = "Partially Dispatched"
    completed = "Completed"


class PurchaseStatus(str, enum.Enum):
    draft = "Draft"
    ordered = "Ordered"
    partially_received = "Partially Received"
    received = "Received"
    cancelled = "Cancelled"


class QuotationStatus(str, enum.Enum):
    draft = "Draft"
    sent = "Sent"
    accepted = "Accepted"
    rejected = "Rejected"
    expired = "Expired"


class QuotationType(str, enum.Enum):
    manufacturing = "Manufacturing"
    trading = "Trading"


class MovementType(str, enum.Enum):
    receipt = "RECEIPT"
    issue = "ISSUE"
    consumption = "CONSUMPTION"
    production_output = "PRODUCTION_OUTPUT"
    dispatch = "DISPATCH"
    adjustment = "ADJUSTMENT"
    opening = "OPENING"
    purchase_receipt = "PURCHASE_RECEIPT"
    rm_consumption = "RM_CONSUMPTION"
    transfer = "TRANSFER"


class PlanType(str, enum.Enum):
    production = "PRODUCTION_PLAN"
    dispatch = "DISPATCH_PLAN"


# ---------------------------------------------------------------------------
# Master data
# ---------------------------------------------------------------------------
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(160), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(Enum(UserRole), default=UserRole.viewer, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_login_ip: Mapped[str] = mapped_column(String(64), default="")
    auth_provider: Mapped[str] = mapped_column(String(20), default="password")
    sso_subject: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class FeatureToggle(Base):
    __tablename__ = "feature_toggles"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class GcsAsset(Base):
    __tablename__ = "gcs_assets"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), default="asset")
    bucket: Mapped[str] = mapped_column(String(120))
    object_path: Mapped[str] = mapped_column(String(500))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    code: Mapped[str] = mapped_column(String(60), default="", index=True)
    company: Mapped[str] = mapped_column(String(255), default="")
    contact_person: Mapped[str] = mapped_column(String(160), default="")
    phone: Mapped[str] = mapped_column(String(60), default="")
    email: Mapped[str] = mapped_column(String(160), default="")
    address: Mapped[str] = mapped_column(Text, default="")
    gstin: Mapped[str] = mapped_column(String(40), default="")
    is_plant: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str] = mapped_column(Text, default="")
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    confirmation_status: Mapped[str] = mapped_column(String(60), default="CONFIRMED", index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class CustomerAlias(Base):
    """Original source spelling of a customer name (never silently merged)."""

    __tablename__ = "customer_aliases"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    alias: Mapped[str] = mapped_column(String(255), index=True)
    match_rule: Mapped[str] = mapped_column(String(80), default="EXACT_SOURCE")
    source_sheet: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    customer: Mapped[Customer] = relationship()


class Salesperson(Base):
    """Salesperson / owner names (DISPATCH col A, PLANE col A). Never a customer."""

    __tablename__ = "salespersons"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ReportingPeriod(Base):
    """Monthly reporting period (e.g. August 2026) with workbook metadata."""

    __tablename__ = "reporting_periods"
    __table_args__ = (UniqueConstraint("year", "month", name="uq_period_year_month"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)
    working_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    days_comp: Mapped[float | None] = mapped_column(Float, nullable=True)
    balance_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_file: Mapped[str] = mapped_column(String(255), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ImportBatch(Base):
    """One isolated migration run. Live data is never touched by a batch."""

    __tablename__ = "import_batches"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_file: Mapped[str] = mapped_column(String(255), default="")
    period_label: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(40), default="IMPORTED", index=True)
    # IMPORTED -> VALIDATED -> READY_FOR_PROMOTION / NOT_READY_FOR_PROMOTION
    hard_errors: Mapped[str] = mapped_column(Text, default="")
    warnings: Mapped[str] = mapped_column(Text, default="")
    stats: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Supplier(Base):
    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), index=True)
    code: Mapped[str] = mapped_column(String(60), default="", index=True)
    company: Mapped[str] = mapped_column(String(255), default="")
    contact_person: Mapped[str] = mapped_column(String(160), default="")
    phone: Mapped[str] = mapped_column(String(60), default="")
    email: Mapped[str] = mapped_column(String(160), default="")
    address: Mapped[str] = mapped_column(Text, default="")
    gstin: Mapped[str] = mapped_column(String(40), default="")
    materials: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("item_code", "model", name="uq_product_code_model"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    item_code: Mapped[str] = mapped_column(String(80), default="", index=True)
    model: Mapped[str] = mapped_column(String(500), index=True)
    name: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[ProductCategory] = mapped_column(
        Enum(ProductCategory), default=ProductCategory.store, index=True
    )
    uom: Mapped[str] = mapped_column(String(30), default="Each")
    min_stock_level: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_type: Mapped[ProductSourceType] = mapped_column(
        Enum(ProductSourceType), default=ProductSourceType.unknown, index=True
    )
    family: Mapped[str] = mapped_column(String(120), default="", index=True)
    sourcing_note: Mapped[str] = mapped_column(Text, default="")
    source_sheet: Mapped[str] = mapped_column(String(120), default="")
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True, index=True)
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    stock: Mapped[list[Inventory]] = relationship(back_populates="product", cascade="all, delete-orphan")


class ProductAlias(Base):
    """Alternate/legacy identifier for a product (typo codes, float codes,
    leading-zero variants). Linkage only — no silent merging."""

    __tablename__ = "product_aliases"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    alias_code: Mapped[str] = mapped_column(String(120), default="", index=True)
    alias_model: Mapped[str] = mapped_column(String(500), default="")
    match_rule: Mapped[str] = mapped_column(String(80), default="EXACT_SOURCE")
    status: Mapped[str] = mapped_column(String(40), default="SUGGESTED")
    source_sheet: Mapped[str] = mapped_column(String(120), default="")
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    product: Mapped[Product] = relationship()


class Plant(Base):
    """Ship-to location / customer plant (G-6, C-33, CPG, EATON, ...)."""

    __tablename__ = "plants"
    __table_args__ = (UniqueConstraint("name", name="uq_plant_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160), index=True)
    code: Mapped[str] = mapped_column(String(60), default="", index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    customer: Mapped[Customer | None] = relationship()


class EmployeeStatus(str, enum.Enum):
    active = "Active"
    inactive = "Inactive"


class Employee(Base):
    """HR employee master (HR & Payroll Department / Employee Management)."""

    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(primary_key=True)
    employee_code: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160), index=True)
    mobile: Mapped[str] = mapped_column(String(30), default="")
    email: Mapped[str] = mapped_column(String(160), default="")
    department: Mapped[str] = mapped_column(String(120), default="", index=True)
    designation: Mapped[str] = mapped_column(String(120), default="", index=True)
    joining_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Personal identification & bank details (sensitive, admin-only access).
    aadhaar_number: Mapped[str] = mapped_column(String(20), default="")
    pan_number: Mapped[str] = mapped_column(String(20), default="")
    bank_account_number: Mapped[str] = mapped_column(String(40), default="")
    ifsc_code: Mapped[str] = mapped_column(String(20), default="")
    bank_name: Mapped[str] = mapped_column(String(160), default="")
    branch_name: Mapped[str] = mapped_column(String(160), default="")
    # Statutory / payroll details (Advanced Edit). All optional and additive.
    pf_applicable: Mapped[str] = mapped_column(String(30), default="")
    uan: Mapped[str] = mapped_column(String(20), default="")
    pf_member_id: Mapped[str] = mapped_column(String(60), default="")
    pf_joining_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    pf_exit_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    previous_pf_membership: Mapped[str] = mapped_column(String(20), default="")
    esic_applicable: Mapped[str] = mapped_column(String(30), default="")
    esic_ip_number: Mapped[str] = mapped_column(String(30), default="")
    esic_joining_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    esic_exit_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    esic_registration_status: Mapped[str] = mapped_column(String(30), default="")
    verification_status: Mapped[str] = mapped_column(String(30), default="")
    verified_by: Mapped[str] = mapped_column(String(160), default="")
    verification_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    remarks: Mapped[str] = mapped_column(String(500), default="")
    supporting_document_ref: Mapped[str] = mapped_column(String(255), default="")
    job_leave_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[EmployeeStatus] = mapped_column(
        Enum(EmployeeStatus), default=EmployeeStatus.active, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------------------
# Raw material & purchase
# ---------------------------------------------------------------------------
class RawMaterialBalance(Base):
    """Raw-material monthly position from the RAW MATERIAL sheet."""

    __tablename__ = "raw_material_balances"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    report_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    schedule_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    ask_till_date: Mapped[float | None] = mapped_column(Float, nullable=True)
    inward_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    completion_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    balance_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    opening_stock: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_stock: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_stock: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True, index=True)
    notes: Mapped[str] = mapped_column(Text, default="")

    product: Mapped[Product] = relationship()


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    po_number: Mapped[str] = mapped_column(String(120), index=True)
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id"), nullable=True, index=True)
    supplier_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    # Snapshot of manually entered Import PO supplier details. Import POs may
    # use suppliers that do not exist in the master, so these stay on the PO
    # and never create/update a Supplier record.
    supplier_address: Mapped[str] = mapped_column(Text, default="")
    supplier_email: Mapped[str] = mapped_column(String(160), default="")
    order_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[PurchaseStatus] = mapped_column(
        Enum(PurchaseStatus), default=PurchaseStatus.ordered, index=True
    )
    total_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    notes: Mapped[str] = mapped_column(Text, default="")
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    po_type: Mapped[str] = mapped_column(String(20), default="regular")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    # Link to the PRN this PO fulfils (nullable; one PRN may map to several POs).
    # Plain integer reference (no FK) so the column is purely additive on
    # existing databases; the PRN remains authoritative for its own lifecycle.
    prn_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    # Client-supplied dedupe token: a replayed create request returns the PO
    # created by the first attempt instead of inserting a duplicate.
    idempotency_key: Mapped[str | None] = mapped_column(String(80), nullable=True)

    lines: Mapped[list[PurchaseOrderLine]] = relationship(back_populates="po", cascade="all, delete-orphan")
    supplier: Mapped[Supplier | None] = relationship()


class PurchaseOrderLine(Base):
    __tablename__ = "purchase_order_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    item_code: Mapped[str] = mapped_column(String(120), default="", index=True)
    make: Mapped[str] = mapped_column(String(120), default="")
    quantity: Mapped[float] = mapped_column(Float, default=0)
    received_qty: Mapped[float] = mapped_column(Float, default=0)
    rate: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    amount: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    uom: Mapped[str] = mapped_column(String(30), default="")
    tax_percent: Mapped[float | None] = mapped_column(Float, nullable=True)
    discount_percent: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The PRN line this PO line fulfils (nullable; additive, no FK).
    prn_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)

    po: Mapped[PurchaseOrder] = relationship(back_populates="lines")
    product: Mapped[Product | None] = relationship()


# ---------------------------------------------------------------------------
# Inventory
# ---------------------------------------------------------------------------
class Inventory(Base):
    __tablename__ = "inventory"
    __table_args__ = (UniqueConstraint("product_id", "plant_id", name="uq_inventory_product_plant"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    plant_id: Mapped[int | None] = mapped_column(ForeignKey("plants.id"), nullable=True, index=True)
    opening_stock: Mapped[float] = mapped_column(Float, nullable=False, server_default="0", default=0)
    received_qty: Mapped[float] = mapped_column(Float, nullable=False, server_default="0", default=0)
    issued_qty: Mapped[float] = mapped_column(Float, nullable=False, server_default="0", default=0)
    current_stock: Mapped[float] = mapped_column(Float, nullable=False, server_default="0", default=0)
    min_level: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    product: Mapped[Product] = relationship(back_populates="stock")
    plant: Mapped[Plant | None] = relationship()


class StockMovement(Base):
    __tablename__ = "stock_movements"
    __table_args__ = (Index("ix_movement_product_date", "product_id", "transaction_date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    plant_id: Mapped[int | None] = mapped_column(ForeignKey("plants.id"), nullable=True, index=True)
    movement_type: Mapped[MovementType] = mapped_column(Enum(MovementType), index=True)
    quantity: Mapped[float] = mapped_column(Float, default=0)
    transaction_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    ref_type: Mapped[str] = mapped_column(String(80), default="")
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    source_sheet: Mapped[str] = mapped_column(String(120), default="")
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True, index=True)
    remarks: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    product: Mapped[Product] = relationship()
    plant: Mapped[Plant | None] = relationship()


# ---------------------------------------------------------------------------
# Stock transfers (Main Store -> Dispatch / Production)
# ---------------------------------------------------------------------------
class StockTransfer(Base):
    """Location-to-location stock movement document.

    Main Store is plant_id = NULL (existing convention). Internal locations
    (Dispatch, Production) are seeded Plants. Customer is optional transaction
    reference only — no allocation/reservation concept.
    """

    __tablename__ = "stock_transfers"

    id: Mapped[int] = mapped_column(primary_key=True)
    transfer_no: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    from_plant_id: Mapped[int | None] = mapped_column(ForeignKey("plants.id"), nullable=True, index=True)
    to_plant_id: Mapped[int] = mapped_column(ForeignKey("plants.id"), index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    transfer_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    lines: Mapped[list[StockTransferLine]] = relationship(back_populates="transfer", cascade="all, delete-orphan")
    from_plant: Mapped[Plant | None] = relationship(foreign_keys=[from_plant_id])
    to_plant: Mapped[Plant | None] = relationship(foreign_keys=[to_plant_id])
    customer: Mapped[Customer | None] = relationship()


class StockTransferLine(Base):
    __tablename__ = "stock_transfer_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    transfer_id: Mapped[int] = mapped_column(ForeignKey("stock_transfers.id"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True, index=True)
    item_code: Mapped[str] = mapped_column(String(120), default="", index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    quantity: Mapped[float] = mapped_column(Float, default=0)

    transfer: Mapped[StockTransfer] = relationship(back_populates="lines")
    product: Mapped[Product | None] = relationship()


# ---------------------------------------------------------------------------
# Simple customer dispatch (stock-based, additive to Sales-Order Dispatch)
# ---------------------------------------------------------------------------
class CustomerDispatch(Base):
    """Actual dispatch of stock OUT of the Dispatch location to a customer.

    Each dispatch is an independent, date-wise historical transaction. Customer
    is optional (transaction reference). Independent from the sales-order-driven
    `Dispatch` module which remains untouched.
    """

    __tablename__ = "customer_dispatches"

    id: Mapped[int] = mapped_column(primary_key=True)
    dispatch_no: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    plant_id: Mapped[int | None] = mapped_column(ForeignKey("plants.id"), nullable=True, index=True)
    dispatch_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    remarks: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    lines: Mapped[list[CustomerDispatchLine]] = relationship(back_populates="dispatch", cascade="all, delete-orphan")
    customer: Mapped[Customer | None] = relationship()
    plant: Mapped[Plant | None] = relationship()


class CustomerDispatchLine(Base):
    __tablename__ = "customer_dispatch_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    dispatch_id: Mapped[int] = mapped_column(ForeignKey("customer_dispatches.id"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True, index=True)
    item_code: Mapped[str] = mapped_column(String(120), default="", index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    quantity: Mapped[float] = mapped_column(Float, default=0)

    dispatch: Mapped[CustomerDispatch] = relationship(back_populates="lines")
    product: Mapped[Product | None] = relationship()


# ---------------------------------------------------------------------------
# Packaging List
# ---------------------------------------------------------------------------
class PackagingList(Base):
    __tablename__ = "packaging_lists"

    id: Mapped[int] = mapped_column(primary_key=True)
    list_no: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    list_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    item_description: Mapped[str] = mapped_column(Text, default="")
    less_default: Mapped[float] = mapped_column(Float, default=0)
    total_gross_wt: Mapped[float] = mapped_column(Float, default=0)
    total_less: Mapped[float] = mapped_column(Float, default=0)
    total_net_wt: Mapped[float] = mapped_column(Float, default=0)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    customer: Mapped[Customer | None] = relationship()
    created_by: Mapped["User | None"] = relationship("User")
    lines: Mapped[list["PackagingListLine"]] = relationship(
        back_populates="packaging_list", cascade="all, delete-orphan"
    )


class PackagingListLine(Base):
    __tablename__ = "packaging_list_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    packaging_list_id: Mapped[int] = mapped_column(ForeignKey("packaging_lists.id"), index=True)
    sr_no: Mapped[int] = mapped_column(Integer, default=0)
    gross_wt: Mapped[float] = mapped_column(Float, default=0)
    less: Mapped[float] = mapped_column(Float, default=0)
    net_wt: Mapped[float] = mapped_column(Float, default=0)

    packaging_list: Mapped[PackagingList] = relationship(back_populates="lines")


# ---------------------------------------------------------------------------
# Production
# ---------------------------------------------------------------------------
class ProductionOrder(Base):
    __tablename__ = "production_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    salesperson_id: Mapped[int | None] = mapped_column(ForeignKey("salespersons.id"), nullable=True)
    sales_order_id: Mapped[int | None] = mapped_column(ForeignKey("sales_orders.id"), nullable=True, index=True)
    sales_order_line_id: Mapped[int | None] = mapped_column(ForeignKey("sales_order_lines.id"), nullable=True, index=True)
    section: Mapped[str] = mapped_column(String(120), default="", index=True)
    schedule_qty: Mapped[float] = mapped_column(Float, default=0)
    ask_till_date: Mapped[float | None] = mapped_column(Float, nullable=True)
    produced_qty: Mapped[float] = mapped_column(Float, default=0)
    completion_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    balance_qty: Mapped[float] = mapped_column(Float, default=0)
    opening_stock: Mapped[float] = mapped_column(Float, default=0)
    source_sheet: Mapped[str] = mapped_column(String(120), default="")
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True, index=True)
    period_id: Mapped[int | None] = mapped_column(ForeignKey("reporting_periods.id"), nullable=True, index=True)
    status: Mapped[ProductionStatus] = mapped_column(
        Enum(ProductionStatus), default=ProductionStatus.planned, index=True
    )
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    completion_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    report_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    remarks: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    product: Mapped[Product] = relationship()
    customer: Mapped[Customer | None] = relationship()
    salesperson: Mapped[Salesperson | None] = relationship()
    sales_order: Mapped[SalesOrder | None] = relationship()
    sales_order_line: Mapped["SalesOrderLine | None"] = relationship("SalesOrderLine")
    movements: Mapped[list[ProductionMovement]] = relationship(
        back_populates="production_order", cascade="all, delete-orphan"
    )


class ProductionMovement(Base):
    __tablename__ = "production_movements"

    id: Mapped[int] = mapped_column(primary_key=True)
    production_order_id: Mapped[int] = mapped_column(ForeignKey("production_orders.id"), index=True)
    quantity: Mapped[float] = mapped_column(Float, default=0)
    production_date: Mapped[date] = mapped_column(Date, index=True)
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True, index=True)

    production_order: Mapped[ProductionOrder] = relationship(back_populates="movements")


# ---------------------------------------------------------------------------
# Sales orders
# ---------------------------------------------------------------------------
class SalesOrder(Base):
    __tablename__ = "sales_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(120), index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    customer_contact: Mapped[str] = mapped_column(String(60), default="")
    customer_email: Mapped[str] = mapped_column(String(160), default="")
    order_type: Mapped[OrderType] = mapped_column(Enum(OrderType), default=OrderType.oem, index=True)
    local_order_type: Mapped[str] = mapped_column(String(20), default="TRADING")
    customer_po_no: Mapped[str] = mapped_column(String(120), default="", index=True)
    so_no: Mapped[str] = mapped_column(String(120), default="")
    salesperson_id: Mapped[int | None] = mapped_column(ForeignKey("salespersons.id"), nullable=True)
    period_id: Mapped[int | None] = mapped_column(ForeignKey("reporting_periods.id"), nullable=True, index=True)
    order_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    required_delivery_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[OrderStatus] = mapped_column(Enum(OrderStatus), default=OrderStatus.new, index=True)
    total_value: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    remarks: Mapped[str] = mapped_column(Text, default="")
    transport_name: Mapped[str] = mapped_column(String(160), default="")
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    source_sheet: Mapped[str] = mapped_column(String(120), default="")
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    customer: Mapped[Customer | None] = relationship()
    salesperson: Mapped[Salesperson | None] = relationship()
    lines: Mapped[list[SalesOrderLine]] = relationship(back_populates="order", cascade="all, delete-orphan")
    dispatches: Mapped[list[Dispatch]] = relationship(back_populates="sales_order")


class SalesOrderLine(Base):
    __tablename__ = "sales_order_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("sales_orders.id"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    item_code: Mapped[str] = mapped_column(String(120), default="", index=True)
    quantity: Mapped[float] = mapped_column(Float, default=0)
    schedule_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    ask_till_date: Mapped[float | None] = mapped_column(Float, nullable=True)
    completion_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    balance_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    opening_stock: Mapped[float | None] = mapped_column(Float, nullable=True)
    uom: Mapped[str] = mapped_column(String(30), default="")
    customer_po_no: Mapped[str] = mapped_column(String(120), default="")
    unit_price: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    less: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    amount: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True, index=True)

    order: Mapped[SalesOrder] = relationship(back_populates="lines")
    product: Mapped[Product | None] = relationship()


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------
class Dispatch(Base):
    __tablename__ = "dispatches"

    id: Mapped[int] = mapped_column(primary_key=True)
    dispatch_no: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    plant_id: Mapped[int | None] = mapped_column(ForeignKey("plants.id"), nullable=True, index=True)
    sales_order_id: Mapped[int | None] = mapped_column(ForeignKey("sales_orders.id"), nullable=True, index=True)
    salesperson_id: Mapped[int | None] = mapped_column(ForeignKey("salespersons.id"), nullable=True)
    sales_person: Mapped[str] = mapped_column(String(120), default="")
    period_id: Mapped[int | None] = mapped_column(ForeignKey("reporting_periods.id"), nullable=True, index=True)
    schedule_qty: Mapped[float] = mapped_column(Float, default=0)
    ask_till_date: Mapped[float | None] = mapped_column(Float, nullable=True)
    dispatched_qty: Mapped[float] = mapped_column(Float, default=0)
    completion_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    balance_qty: Mapped[float] = mapped_column(Float, default=0)
    opening_stock: Mapped[float] = mapped_column(Float, default=0)
    status: Mapped[DispatchStatus] = mapped_column(
        Enum(DispatchStatus), default=DispatchStatus.pending, index=True
    )
    dispatch_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    delivery_status: Mapped[str] = mapped_column(String(120), default="")
    transport_details: Mapped[str] = mapped_column(Text, default="")
    report_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    source_sheet: Mapped[str] = mapped_column(String(120), default="")
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True, index=True)
    remarks: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    customer: Mapped[Customer | None] = relationship()
    plant: Mapped[Plant | None] = relationship()
    salesperson: Mapped[Salesperson | None] = relationship()
    sales_order: Mapped[SalesOrder | None] = relationship(back_populates="dispatches")
    lines: Mapped[list[DispatchLine]] = relationship(back_populates="dispatch", cascade="all, delete-orphan")


class DispatchLine(Base):
    __tablename__ = "dispatch_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    dispatch_id: Mapped[int] = mapped_column(ForeignKey("dispatches.id"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True, index=True)
    sales_order_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    quantity: Mapped[float] = mapped_column(Float, default=0)
    # Product-wise scheduled quantity for THIS line, derived from the linked
    # order line (SalesOrderLine.schedule_qty ?? quantity) at write time. NULL on
    # legacy rows that cannot be mapped reliably — preserved for manual review.
    schedule_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    dispatch_date: Mapped[date] = mapped_column(Date, index=True)
    rate: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True, index=True)

    dispatch: Mapped[Dispatch] = relationship(back_populates="lines")
    product: Mapped[Product | None] = relationship()


# ---------------------------------------------------------------------------
# Plans (production / dispatch plane)
# ---------------------------------------------------------------------------
class Plan(Base):
    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_type: Mapped[PlanType] = mapped_column(Enum(PlanType), index=True)
    model: Mapped[str] = mapped_column(String(500), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True, index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    sales_order_id: Mapped[int | None] = mapped_column(ForeignKey("sales_orders.id"), nullable=True, index=True)
    quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    rate: Mapped[float | None] = mapped_column(Numeric(14, 2), nullable=True)
    weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    owner: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(80), default="PENDING", index=True)
    plan_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    source_excel: Mapped[str] = mapped_column(String(255), default="")
    source_sheet: Mapped[str] = mapped_column(String(120), default="")
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True, index=True)
    remarks: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    product: Mapped[Product | None] = relationship()
    customer: Mapped[Customer | None] = relationship()
    sales_order: Mapped[SalesOrder | None] = relationship()


# ---------------------------------------------------------------------------
# Purchase requirements (shortage detection engine)
# ---------------------------------------------------------------------------
class PurchaseRequirement(Base):
    """A detected shortage for a customer/order requirement.

    Shortage = required - available. Category derives from product
    source_type: MANUFACTURED -> production, TRADING -> purchase,
    MIXED/UNKNOWN -> decision required (user picks the source).
    Status lifecycle: Pending -> In Progress -> Ordered -> Received -> Completed.
    """

    __tablename__ = "purchase_requirements"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    sales_order_id: Mapped[int | None] = mapped_column(ForeignKey("sales_orders.id"), nullable=True, index=True)
    sales_order_line_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    required_qty: Mapped[float] = mapped_column(Float, default=0)
    available_qty: Mapped[float] = mapped_column(Float, default=0)
    shortage_qty: Mapped[float] = mapped_column(Float, default=0)
    category: Mapped[str] = mapped_column(String(40), default="PURCHASE", index=True)
    # PRODUCTION | PURCHASE | DECISION
    action: Mapped[str] = mapped_column(String(40), default="REQUIRED")
    requirement_type: Mapped[str] = mapped_column(String(40), default="TRADING_PRODUCT", index=True)
    status: Mapped[str] = mapped_column(String(40), default="Pending", index=True)
    source_type: Mapped[str] = mapped_column(String(60), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    product: Mapped[Product] = relationship()
    customer: Mapped[Customer | None] = relationship()
    sales_order: Mapped[SalesOrder | None] = relationship()


# ---------------------------------------------------------------------------
# Bill of Materials (BOM)
# ---------------------------------------------------------------------------
class BOM(Base):
    """BOM header — ONE BOM (unique BOM Code) groups MULTIPLE raw material lines."""
    __tablename__ = "boms"

    id: Mapped[int] = mapped_column(primary_key=True)
    bom_code: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    effective_date: Mapped[date] = mapped_column(Date, default=date.today)
    version: Mapped[int] = mapped_column(Integer, default=1)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    product: Mapped[Product] = relationship(foreign_keys=[product_id])
    lines: Mapped[list[BillOfMaterial]] = relationship(
        back_populates="bom", cascade="all, delete-orphan", foreign_keys="BillOfMaterial.bom_id",
    )


class BillOfMaterial(Base):
    """Raw Material line under a BOM (product → raw material mapping).
    User-entered, never invented."""
    __tablename__ = "bill_of_materials"
    __table_args__ = (UniqueConstraint("product_id", "raw_material_product_id", "version",
                                       name="uq_bom_product_rm_version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    bom_id: Mapped[int | None] = mapped_column(ForeignKey("boms.id"), nullable=True, index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    raw_material_product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    quantity_per_unit: Mapped[float] = mapped_column(Float, default=0)
    uom: Mapped[str] = mapped_column(String(30), default="KG")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    effective_date: Mapped[date] = mapped_column(Date, default=date.today)
    version: Mapped[int] = mapped_column(Integer, default=1)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    product: Mapped[Product] = relationship(foreign_keys=[product_id])
    raw_material: Mapped[Product] = relationship(foreign_keys=[raw_material_product_id])
    bom: Mapped[BOM | None] = relationship(back_populates="lines", foreign_keys=[bom_id])


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------
class AlertType(str, enum.Enum):
    purchase_required = "PURCHASE_REQUIRED"
    raw_material_shortage = "RAW_MATERIAL_SHORTAGE"
    production_material_shortage = "PRODUCTION_MATERIAL_SHORTAGE"
    stock_shortage = "STOCK_SHORTAGE"
    pending_po = "PENDING_PO"
    over_fulfilled = "OVER_FULFILLED"
    validation_warning = "VALIDATION_WARNING"


class AlertPriority(str, enum.Enum):
    critical = "CRITICAL"
    high = "HIGH"
    medium = "MEDIUM"
    low = "LOW"


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[AlertType] = mapped_column(Enum(AlertType), index=True)
    priority: Mapped[AlertPriority] = mapped_column(
        Enum(AlertPriority), default=AlertPriority.medium, index=True)
    message: Mapped[str] = mapped_column(Text, default="")
    entity_type: Mapped[str] = mapped_column(String(80), default="")
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_role: Mapped[str] = mapped_column(String(60), default="")
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    status: Mapped[str] = mapped_column(String(40), default="OPEN", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------
class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(60), index=True)
    entity: Mapped[str] = mapped_column(String(120), index=True)
    entity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    details: Mapped[str] = mapped_column(Text, default="")
    ip: Mapped[str] = mapped_column(String(60), default="")
    changes: Mapped[str] = mapped_column(Text, default="")
    created_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


@event.listens_for(AuditLog, "before_update")
def _audit_log_immutable(mapper, connection, target):
    raise ValueError("Audit log rows are immutable")


class MigrationLog(Base):
    __tablename__ = "migration_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_sheet: Mapped[str] = mapped_column(String(120))
    target_table: Mapped[str] = mapped_column(String(120))
    rows_imported: Mapped[int] = mapped_column(Integer, default=0)
    rows_skipped: Mapped[int] = mapped_column(Integer, default=0)
    assumptions: Mapped[str] = mapped_column(Text, default="")
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    status: Mapped[str] = mapped_column(String(40), default="completed")


class EmailType(str, enum.Enum):
    order_confirmation = "Order Confirmation"
    dispatch_email = "Dispatch Email"
    quotation = "Quotation"


class EmailLog(Base):
    __tablename__ = "email_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    sales_order_id: Mapped[int | None] = mapped_column(ForeignKey("sales_orders.id"), nullable=True, index=True)
    dispatch_id: Mapped[int | None] = mapped_column(ForeignKey("dispatches.id"), nullable=True, index=True)
    quotation_id: Mapped[int | None] = mapped_column(ForeignKey("quotations.id"), nullable=True, index=True)
    email_type: Mapped[EmailType] = mapped_column(Enum(EmailType), index=True)
    cc: Mapped[str] = mapped_column(String(500), default="")
    recipient: Mapped[str] = mapped_column(String(160), index=True)
    subject: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(40), index=True, default="pending")  # sent / failed
    error_message: Mapped[str] = mapped_column(Text, default="")
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)

    sales_order: Mapped[SalesOrder | None] = relationship()
    dispatch: Mapped[Dispatch | None] = relationship()
    quotation: Mapped[Quotation | None] = relationship()


class TermsTemplate(Base):
    """Reusable Terms & Conditions content for quotations."""

    __tablename__ = "terms_templates"
    __table_args__ = (UniqueConstraint("name", name="uq_terms_template_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160), index=True)
    content: Mapped[str] = mapped_column(Text, default="")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


# Company identities a quotation can be issued under. The quotation form only
# offers these values, and the API rejects anything else.
QUOTATION_COMPANY_NAMES: tuple[str, ...] = ("KALIKA ENTERPRISES", "KALIKA INFOTECH")


def normalize_quotation_company(value: str | None) -> str:
    """Return the canonical company name for a case-insensitive match.

    Raises ValueError for unsupported values so callers (e.g. the API schemas)
    can reject them.
    """
    candidate = (value or "").strip()
    for name in QUOTATION_COMPANY_NAMES:
        if candidate.upper() == name.upper():
            return name
    raise ValueError(
        "Company name must be one of: " + ", ".join(QUOTATION_COMPANY_NAMES)
    )


class Quotation(Base):
    """Customer quotation (commercial pre-order document)."""

    __tablename__ = "quotations"
    __table_args__ = (
        UniqueConstraint("quotation_no", "revision", name="uq_quotation_no_revision"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    quotation_no: Mapped[str] = mapped_column(String(120), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    revised_from_id: Mapped[int | None] = mapped_column(ForeignKey("quotations.id"), nullable=True, index=True)
    quotation_type: Mapped[QuotationType] = mapped_column(Enum(QuotationType), index=True)
    status: Mapped[QuotationStatus] = mapped_column(
        Enum(QuotationStatus), default=QuotationStatus.draft, index=True
    )

    # Customer information (denormalised copies for historical stability)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(255), default="", index=True)
    customer_contact: Mapped[str] = mapped_column(String(60), default="")
    customer_email: Mapped[str] = mapped_column(String(160), default="")
    customer_address: Mapped[str] = mapped_column(Text, default="")
    customer_gstin: Mapped[str] = mapped_column(String(40), default="")

    # Company information shown on the quotation document
    company_name: Mapped[str] = mapped_column(String(255), default="KALIKA ENTERPRISES")
    company_address: Mapped[str] = mapped_column(Text, default="")
    company_website: Mapped[str] = mapped_column(String(255), default="")
    company_phone: Mapped[str] = mapped_column(String(60), default="")
    contact_email: Mapped[str] = mapped_column(String(160), default="")

    # Quotation metadata
    quote_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    approved_by: Mapped[str] = mapped_column(String(160), default="")
    terms: Mapped[str] = mapped_column(Text, default="")
    payment_days: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Financial totals (stored to guarantee consistency across views/PDF/email)
    subtotal: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    discount_total: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    tax_total: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    total_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)

    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, onupdate=datetime.utcnow)

    customer: Mapped[Customer | None] = relationship()
    created_by: Mapped[User | None] = relationship()
    lines: Mapped[list[QuotationLine]] = relationship(
        back_populates="quotation", cascade="all, delete-orphan", order_by="QuotationLine.id"
    )
    revised_from: Mapped[Quotation | None] = relationship(
        remote_side="Quotation.id", back_populates="revisions"
    )
    revisions: Mapped[list[Quotation]] = relationship(
        back_populates="revised_from", order_by="Quotation.revision"
    )


class QuotationLine(Base):
    """One line item on a customer quotation."""

    __tablename__ = "quotation_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    quotation_id: Mapped[int] = mapped_column(ForeignKey("quotations.id"), index=True)
    product_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True, index=True)

    item_code: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    hsn_code: Mapped[str] = mapped_column(String(60), default="")
    quantity: Mapped[float] = mapped_column(Numeric(14, 3), default=0)
    uom: Mapped[str] = mapped_column(String(30), default="")
    price: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    lead_time: Mapped[str] = mapped_column(String(120), default="")

    discount_percent: Mapped[float | None] = mapped_column(Float, default=0)
    tax_percent: Mapped[float | None] = mapped_column(Float, default=0)

    # Stored line totals for consistency
    basic_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    discount_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    tax_amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)
    amount: Mapped[float] = mapped_column(Numeric(14, 2), default=0)

    quotation: Mapped[Quotation] = relationship(back_populates="lines")
    product: Mapped[Product | None] = relationship()


# ---------------------------------------------------------------------------
# PRN — Purchase Requisition Note (additive, isolated)
# ---------------------------------------------------------------------------
class PRNStatus(str, enum.Enum):
    draft = "Draft"
    pending_approval = "Pending Approval"
    approved = "Approved"
    rejected = "Rejected"
    sent_to_purchase = "Sent to Purchase"
    partially_fulfilled = "Partially Fulfilled"
    completed = "Completed"
    cancelled = "Cancelled"


class PRNLineMode(str, enum.Enum):
    existing = "EXISTING"
    manual = "MANUAL"


class PRN(Base):
    """Purchase Requisition Note header. A PRN is a request document only — it
    never creates purchase orders, goods receipts or stock movements on its own.
    Stock fields on the lines are a point-in-time snapshot for the requester."""

    __tablename__ = "prns"

    id: Mapped[int] = mapped_column(primary_key=True)
    prn_number: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    prn_date: Mapped[date] = mapped_column(Date, default=date.today, index=True)
    department: Mapped[str] = mapped_column(String(120), default="", index=True)
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    requested_by_name: Mapped[str] = mapped_column(String(160), default="")
    required_by_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    priority: Mapped[str] = mapped_column(String(20), default="Normal", index=True)
    requirement_type: Mapped[str] = mapped_column(String(40), default="Production", index=True)
    purpose: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[PRNStatus] = mapped_column(
        Enum(PRNStatus), default=PRNStatus.draft, index=True
    )
    fulfillment_status: Mapped[str] = mapped_column(String(30), default="Pending", index=True)
    rejection_reason: Mapped[str] = mapped_column(Text, default="")
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_by_name: Mapped[str] = mapped_column(String(160), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Optional business reference to an external purchase action (never auto-created).
    purchase_reference: Mapped[str] = mapped_column(String(120), default="")
    production_reference: Mapped[str] = mapped_column(String(120), default="")
    # Printed-form header / sign-off fields (requisition sheet layout).
    company_name: Mapped[str] = mapped_column(String(160), default="")
    department_head: Mapped[str] = mapped_column(String(160), default="")
    checked_by_name: Mapped[str] = mapped_column(String(160), default="")
    purchase_remarks: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    lines: Mapped[list[PRNLine]] = relationship(
        back_populates="prn", cascade="all, delete-orphan", order_by="PRNLine.id"
    )
    requested_by: Mapped[User | None] = relationship(foreign_keys=[requested_by_id])
    approved_by: Mapped[User | None] = relationship(foreign_keys=[approved_by_id])


class PRNLine(Base):
    """One requested material line on a PRN. A manual line (no material_id) is a
    New Material pending master review — its stock is UNKNOWN (NULL), never 0."""

    __tablename__ = "prn_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    prn_id: Mapped[int] = mapped_column(ForeignKey("prns.id"), index=True)
    entry_mode: Mapped[PRNLineMode] = mapped_column(
        Enum(PRNLineMode), default=PRNLineMode.manual
    )
    material_id: Mapped[int | None] = mapped_column(ForeignKey("products.id"), nullable=True, index=True)
    # Inventory location the stock snapshot was read from. NULL = Main Store
    # (the system default, plant_id NULL on Inventory). Read-only reference:
    # a PRN never writes to Inventory.
    plant_id: Mapped[int | None] = mapped_column(ForeignKey("plants.id"), nullable=True, index=True)
    material_code: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    specification: Mapped[str] = mapped_column(Text, default="")
    quantity: Mapped[float] = mapped_column(Float, default=0)
    uom: Mapped[str] = mapped_column(String(30), default="")
    available_stock: Mapped[float | None] = mapped_column(Float, nullable=True)
    reserved_stock: Mapped[float | None] = mapped_column(Float, nullable=True)
    incoming_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    suggested_qty: Mapped[float | None] = mapped_column(Float, nullable=True)
    # PRN-specific stock estimate entered by the requester. This is NEVER an
    # inventory adjustment; the actual stock snapshot stays in available_stock.
    # Who/when are kept for auditability of the override.
    stock_override: Mapped[float | None] = mapped_column(Float, nullable=True)
    stock_overridden_by_name: Mapped[str] = mapped_column(String(160), default="")
    stock_overridden_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    remarks: Mapped[str] = mapped_column(Text, default="")
    attachment_name: Mapped[str] = mapped_column(String(255), default="")
    attachment_path: Mapped[str] = mapped_column(String(500), default="")
    is_new_material: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    prn: Mapped[PRN] = relationship(back_populates="lines")
    material: Mapped[Product | None] = relationship()
    plant: Mapped[Plant | None] = relationship()


class StandardSize(Base):
    """Standard sheet/roll size master.

    Kept separate from Product/Inventory; the optional product_id link only
    references an existing item and never creates or edits one. Tare weights are
    nullable because the source sheet leaves them unspecified; gross weight is
    text so ranges such as "26-27" and units are preserved verbatim.
    """

    __tablename__ = "standard_sizes"
    __table_args__ = (Index("ix_standard_sizes_size", "size_inches", "size_mm"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    size_inches: Mapped[float | None] = mapped_column(Float, nullable=True)
    size_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    number_of_rolls: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tare_weight_6mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    tare_weight_10mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    tare_weight_12mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    gross_weight: Mapped[str] = mapped_column(String(120), default="")
    item_code: Mapped[str] = mapped_column(String(80), default="", index=True)
    material_description: Mapped[str] = mapped_column(Text, default="")
    paper_core_weight: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(30), default="Active", index=True)
    remarks: Mapped[str] = mapped_column(Text, default="")
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id"), nullable=True, index=True
    )
    created_by: Mapped[str] = mapped_column(String(160), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_by: Mapped[str] = mapped_column(String(160), default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    product: Mapped[Product | None] = relationship()


# ---------------------------------------------------------------------------
# Production Records (box-wise) + Weighing Machine integration (additive)
# ---------------------------------------------------------------------------
class TareWeightSetting(Base):
    """Configured Less/Tare weight per Film Size + Core Size.

    ``size`` is the FILM size printed on the packing slip (e.g. "500" = 500 mm).
    ``core_size_mm`` is derived separately from the product suffix (S=6, M=8,
    L=10, XL=12). Both are needed: 500 mm film with a 6 mm core and 500 mm film
    with a 10 mm core have DIFFERENT tare weights. NULL core means a legacy
    setting created before core sizes existed — it is only used when a
    transaction carries no core size; it is NEVER a fallback for a missing
    core-specific setting.

    The applied tare is copied onto each ProductionRecord at capture time, so
    editing a setting later NEVER changes historical Net Weight calculations.
    """

    __tablename__ = "tare_weight_settings"
    __table_args__ = (
        # Uniqueness is grade-aware: (grade_type, category, film_width_mm,
        # core_size_mm) for active rows with a known width. The legacy
        # UniqueConstraint on (size, core_size_mm) was retired by migration
        # 2026_12_09_tare_effective_scope.py; keeping it here would re-introduce
        # the rule on freshly created databases, where a Machine/Maxion/SP row
        # legitimately reuses the same printed size text as a Hand Grade row.
        Index(
            "uq_tare_weight_settings_effective_active",
            "grade_type", "category", "film_width_mm", "core_size_mm",
            unique=True,
            postgresql_where=text("is_active = true AND film_width_mm IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    size: Mapped[str] = mapped_column(String(60), index=True)
    core_size_mm: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    tare_weight: Mapped[float] = mapped_column(Float, default=0)
    uom: Mapped[str] = mapped_column(String(20), default="kg")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    # Effective tare key. ``size`` keeps the original printed/config text for
    # audit. ``film_width_mm`` is the normalized numeric film width used for
    # category-aware lookup. Existing rows are backfilled as HAND / REGULAR by
    # the additive migration; no existing tare value is changed.
    grade_type: Mapped[str] = mapped_column(String(20), default="HAND", index=True)
    category: Mapped[str] = mapped_column(String(30), default="REGULAR", index=True)
    film_width_mm: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    created_by: Mapped[str] = mapped_column(String(160), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_by: Mapped[str] = mapped_column(String(160), default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class MachineConnection(Base):
    """Weighing-machine connection configuration placeholder.

    Records HOW a machine will connect (RS232 / USB serial / TCP-IP / vendor
    API) without performing any live communication. Status is informational
    only: AWAITING_CONFIGURATION (default) / CONNECTED / DISCONNECTED. No COM
    port, baud rate, IP address or protocol is assumed — those details are
    expected from the machine technician before a real adapter is enabled.
    """

    __tablename__ = "machine_connections"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="Weighing Machine 1")
    connection_type: Mapped[str] = mapped_column(String(30), default="NONE", index=True)
    # NONE | RS232 | USB_SERIAL | TCP_IP | VENDOR_API | SIMULATION
    status: Mapped[str] = mapped_column(String(30), default="AWAITING_CONFIGURATION", index=True)
    # AWAITING_CONFIGURATION | CONNECTED | DISCONNECTED
    config_json: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class MachineRawFrame(Base):
    __tablename__ = "machine_raw_frames"

    id: Mapped[int] = mapped_column(primary_key=True)
    device_host: Mapped[str] = mapped_column(String(120), default="", index=True)
    device_port: Mapped[int] = mapped_column(Integer, default=0)
    machine_id: Mapped[str] = mapped_column(String(80), default="", index=True)
    raw_text: Mapped[str] = mapped_column(Text, default="")
    raw_hex: Mapped[str] = mapped_column(Text, default="")
    parser_status: Mapped[str] = mapped_column(String(30), default="RAW", index=True)
    barcode: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    gross_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    transaction_id: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    error_message: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class WeighingTransaction(Base):
    """Raw inbox row for one weighing event (machine / simulation / manual).

    The transaction is the dedupe anchor: `transaction_uid` is unique. Every
    received payload is logged here first with a status so failures and
    duplicate deliveries are auditable and never silently dropped.
    """

    __tablename__ = "weighing_transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_uid: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    machine_id: Mapped[str] = mapped_column(String(80), default="", index=True)
    source: Mapped[str] = mapped_column(String(30), default="MACHINE_API", index=True)
    # MACHINE_API | SIMULATION | MANUAL
    barcode: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    box_number: Mapped[str] = mapped_column(String(60), default="")
    raw_payload: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(30), default="RECEIVED", index=True)
    # RECEIVED | PROCESSED | DUPLICATE | FAILED
    error_message: Mapped[str] = mapped_column(Text, default="")
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0)
    production_record_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Exact weighing instant (UTC naive) and provenance. Set once at receive;
    # retries, recovery and ERP sync only read these columns.
    weighed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    weighed_at_source: Mapped[str] = mapped_column(String(30), default="", index=True)
    production_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    gross_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    tare_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_weight: Mapped[float | None] = mapped_column(Float, nullable=True)


class BridgeHeartbeat(Base):
    """Latest self-reported status of the standalone office-PC Windows Bridge.

    One current row per ``bridge_id``, upserted by the authenticated
    ``POST /production/machine/bridge/heartbeat`` endpoint. This table NEVER
    stores credentials, raw weighing frames or transaction payloads — only
    operational health metadata used by the Machine Integration dashboard.
    Timestamps are stored UTC-naive, like the rest of the ERP.
    """

    __tablename__ = "bridge_heartbeats"

    id: Mapped[int] = mapped_column(primary_key=True)
    bridge_id: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    bridge_version: Mapped[str] = mapped_column(String(40), default="")
    # Instant (UTC) at which the ERP accepted the latest heartbeat.
    last_heartbeat_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    service_running: Mapped[bool] = mapped_column(Boolean, default=False)
    tcp_listener_running: Mapped[bool] = mapped_column(Boolean, default=False)
    tcp_host: Mapped[str] = mapped_column(String(60), default="")
    tcp_port: Mapped[int] = mapped_column(Integer, default=0)
    # JSON array of currently connected TCP client IPs (e.g. the converter).
    connected_client_ips: Mapped[str] = mapped_column(Text, default="[]")
    last_frame_received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_weight_received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_erp_sync_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    queue_pending: Mapped[int] = mapped_column(Integer, default=0)
    queue_in_flight: Mapped[int] = mapped_column(Integer, default=0)
    queue_failed: Mapped[int] = mapped_column(Integer, default=0)
    queue_review: Mapped[int] = mapped_column(Integer, default=0)
    queue_total: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class ProductionRecord(Base):
    """One weighed box (packing-slip equivalent) stored permanently.

    Independent of ProductionOrder/ProductionMovement by design: the weighing
    machine workflow has no customer/sales-order context. Finished-goods stock
    is posted exactly once per record as a `stock_movements` row with
    ref_type='production_record' (see inventory_sync_status +
    inventory_movement_id for traceability).
    """

    __tablename__ = "production_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    box_number: Mapped[str] = mapped_column(String(60), index=True)
    barcode: Mapped[str | None] = mapped_column(String(160), unique=True, nullable=True, index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), index=True)
    product_name: Mapped[str] = mapped_column(String(500), default="")
    # Exact PLU printed on the sticker. This is authoritative for operator
    # displays/exports; Product Master model is kept only as a fallback.
    machine_plu_name: Mapped[str] = mapped_column(String(500), default="")
    size: Mapped[str] = mapped_column(String(60), default="", index=True)
    # Core size used for the tare lookup at capture time (S=6, M=8, L=10,
    # XL=12 mm). Stored so Retry Sync reuses the SAME key and can never pick up
    # a different core's tare. NULL = legacy/manual record without core info.
    core_size_mm: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    grade: Mapped[str] = mapped_column(String(60), default="")
    # HAND / MACHINE / UNKNOWN. UNKNOWN never silently uses a Hand Grade tare.
    grade_type: Mapped[str] = mapped_column(String(20), default="", index=True)
    # REGULAR / PRINTING / MAXION / SP.
    category: Mapped[str] = mapped_column(String(30), default="", index=True)
    # Numeric film width extracted from the original sticker size text.
    film_width_mm: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    micron: Mapped[str] = mapped_column(String(30), default="")
    production_date: Mapped[date] = mapped_column(Date, index=True, default=date.today)
    # Mirrors the anchored weighing instant from WeighingTransaction. Stored on
    # the permanent record so Gross/Tare/Net always carry the same time.
    weighed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    weighed_at_source: Mapped[str] = mapped_column(String(30), default="", index=True)
    gross_weight: Mapped[float] = mapped_column(Float, default=0)
    # Applied tare snapshot (NULL = not configured yet — record kept, clearly flagged)
    tare_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    tare_weight_setting_id: Mapped[int | None] = mapped_column(
        ForeignKey("tare_weight_settings.id"), nullable=True
    )
    # SETTING / MANUAL / LEGACY. Empty means the tare came from an older path.
    tare_source: Mapped[str] = mapped_column(String(20), default="")
    net_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    remark: Mapped[str] = mapped_column(Text, default="")
    machine_transaction_id: Mapped[int | None] = mapped_column(
        ForeignKey("weighing_transactions.id"), nullable=True, index=True
    )
    inventory_movement_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    inventory_sync_status: Mapped[str] = mapped_column(String(20), default="PENDING", index=True)
    # PENDING | SYNCED | FAILED (records without a net weight stay PENDING)
    inventory_sync_error: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(160), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)

    product: Mapped[Product] = relationship()
    tare_setting: Mapped[TareWeightSetting | None] = relationship()
    transaction: Mapped[WeighingTransaction | None] = relationship()
