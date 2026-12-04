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

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Product, ProductCategory, ProductSourceType
from .product_core_size import (  # re-exported for existing ERP callers/tests
    CORE_SIZE_BY_SUFFIX, base_product_name, derive_core_size_mm,
    is_stretch_film, normalize_product_name, product_suffix,
)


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

    # Production currently carries one legacy common product created from the
    # machine's misspelling "STRETCH FIM - M". Reuse that finished/KG row for
    # all four variants rather than creating variant duplicates. This is a
    # mapping fallback only; it never renames or edits the product master.
    for product in rows:
        key = normalize_product_name(product.model)
        if key in {"STRETCH FIM - M", "STRETCH FILM - M"} \
                and product.category == ProductCategory.finished \
                and product.source_type == ProductSourceType.manufactured \
                and (product.uom or "").strip().upper() == "KG":
            return product
    return None
