"""Pure Stretch Film product-suffix -> core-size mapping.

No database, ORM, authentication, or ERP service imports are allowed here.
This module is shared by the ERP TSPL parser and mirrored into the standalone
Kalika Weighing Bridge so both derive core size identically.

    STRETCH FILM - S   -> 6 mm core
    STRETCH FILM - M   -> 8 mm core   (tare information pending)
    STRETCH FILM - L   -> 10 mm core
    STRETCH FILM - XL  -> 12 mm core

The printed ``Size`` field is the FILM width (for example 500 mm). It is never
used to guess the core size.
"""
from __future__ import annotations

import re

CORE_SIZE_BY_SUFFIX: dict[str, int] = {"S": 6, "M": 8, "L": 10, "XL": 12}

# Whole-name match: only a real suffix is interpreted. Names such as
# "Stretch Film 400" (legacy) have no suffix and resolve to no core size.
_SUFFIX_RE = re.compile(r"^\s*STRETCH\s+FILM\s*-\s*(XL|S|M|L)\s*$", re.I)
# The live machine has also emitted the misspelled label "STRETCH FIM - M".
# Treat it as the same variant for core derivation/product reuse only; this
# never creates or renames a product master.
_FIM_SUFFIX_RE = re.compile(r"^\s*STRETCH\s+FIM\s*-\s*(XL|S|M|L)\s*$", re.I)
_BASE_RE = re.compile(r"^\s*(STRETCH\s+FILM)\s*$", re.I)
_BASE_NAME = "STRETCH FILM"


def normalize_product_name(name: str | None) -> str:
    """Case/whitespace-insensitive comparison form of a printed product name."""
    return " ".join((name or "").upper().split())


def product_suffix(name: str | None) -> str | None:
    """Return S/M/L/XL only when the name is a suffixed Stretch Film label."""
    match = _SUFFIX_RE.match(name or "") or _FIM_SUFFIX_RE.match(name or "")
    return match.group(1).upper() if match else None


def derive_core_size_mm(name: str | None) -> int | None:
    """Derive core size from a printed product name; None means unknown.

    Unknown, legacy, or malformed names never produce a guessed core size and
    never produce zero.
    """
    suffix = product_suffix(name)
    return CORE_SIZE_BY_SUFFIX.get(suffix) if suffix else None


def is_stretch_film(name: str | None) -> bool:
    """True for suffixed Stretch Film labels and the common base name."""
    key = normalize_product_name(name)
    return bool(_SUFFIX_RE.match(key) or _FIM_SUFFIX_RE.match(key)
                or _BASE_RE.match(key))


def base_product_name(name: str | None) -> str | None:
    """Canonical common item name for a suffixed Stretch Film label."""
    return _BASE_NAME if is_stretch_film(name) else None
