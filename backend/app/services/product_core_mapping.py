"""Stretch Film product-suffix -> core-size mapping (6/8/10/12 mm).

Stretch Film uses ONE common Item Code in the product master. The suffix on
the printed product name identifies the CORE size only — it is NOT a separate
product and it is NOT the film width printed in the `Size` field.

    STRETCH FILM - S   -> 6 mm core
    STRETCH FILM - M   -> 8 mm core   (tare information pending)
    STRETCH FILM - L   -> 10 mm core
    STRETCH FILM - XL  -> 12 mm core

Example: Product "STRETCH FILM - S", Size "500" means 500 mm FILM size with a
6 mm core. The two values must never be confused.

This module is deliberately free of the weighing ingestion service so it can
be used by the parser, the gateway and the service without import cycles.
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Product

CORE_SIZE_BY_SUFFIX: dict[str, int] = {"S": 6, "M": 8, "L": 10, "XL": 12}

# Whole-name match: only a real suffix is interpreted. Names such as
# "Stretch Film 400" (legacy) have no suffix and resolve to no core size.
_SUFFIX_RE = re.compile(
    r"^\s*STRETCH\s+FILM\s*-\s*(XL|S|M|L)\s*$", re.I
)
_BASE_RE = re.compile(r"^\s*(STRETCH\s+FILM)\s*$", re.I)
_BASE_NAME = "STRETCH FILM"


def normalize_product_name(name: str | None) -> str:
    """Case/whitespace-insensitive comparison form of a printed product name."""
    return " ".join((name or "").upper().split())


def product_suffix(name: str | None) -> str | None:
    """Return S/M/L/XL only when the name is a suffixed Stretch Film label."""
    match = _SUFFIX_RE.match(name or "")
    return match.group(1).upper() if match else None


def derive_core_size_mm(name: str | None) -> int | None:
    """Derive core size from a printed product name; None = unknown, never 0."""
    suffix = product_suffix(name)
    return CORE_SIZE_BY_SUFFIX.get(suffix) if suffix else None


def is_stretch_film(name: str | None) -> bool:
    """True for the suffixed Stretch Film labels AND the common base name."""
    key = normalize_product_name(name)
    return bool(_SUFFIX_RE.match(key) or _BASE_RE.match(key))


def base_product_name(name: str | None) -> str | None:
    """Canonical common item name ('STRETCH FILM') for a suffixed label."""
    return _BASE_NAME if is_stretch_film(name) else None


def find_existing_product(db: Session, name: str, item_code: str = "") -> Product | None:
    """Reuse an existing Stretch Film master record; NEVER create a new one.

    Resolution order: explicit item_code -> exact model name -> the common
    base name (so S/M/L/XL all map to ONE shared item code). Matching is
    case- and whitespace-insensitive.
    """
    ic = (item_code or "").strip()
    if ic:
        found = db.scalars(
            select(Product).where(Product.item_code == ic).limit(1)
        ).first()
        if found:
            return found

    target = normalize_product_name(name)
    base = normalize_product_name(base_product_name(name))
    rows = db.scalars(select(Product)).all()
    for product in rows:                       # exact printed name wins
        if normalize_product_name(product.model) == target:
            return product
    if base:
        for product in rows:                   # shared item code fallback
            if normalize_product_name(product.model) == base:
                return product
    return None
