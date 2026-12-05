"""Additive migration: Stretch Film grade/category tare settings and display metadata.

STATUS: PREPARED ONLY. This module does NOT apply changes on import. Execute it
explicitly only after backup and approval:

    cd backend
    python -m migrations.2026_12_05_stretch_tare_categories

Design:
  * Additive columns only; no drop/recreate, no destructive changes.
  * Existing tare values, gross/tare/net weights, product IDs and transaction
    history are preserved.
  * Existing plain numeric tare settings are backfilled as HAND / REGULAR only
    after each row is verified to have a numeric film width and no category
    suffix. PRK is intentionally NOT inserted as a duplicate setting.
  * One verified Machine Grade setting is inserted only if absent:
    HAND/MACHINE grade separation: MACHINE / REGULAR / 500 mm / 12 mm / 1.2 kg.
  * Production record metadata is backfilled from the original raw_payload; this
    does NOT recalculate tare or net weight.

Read-only verification SQL after applying:

    \\d tare_weight_settings
    \\d production_records
    SELECT grade_type, category, film_width_mm, core_size_mm, COUNT(*)
    FROM tare_weight_settings GROUP BY 1,2,3,4 ORDER BY 1,2,3,4;
    SELECT COUNT(*) FROM production_records WHERE net_weight IS NULL;
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from sqlalchemy import text

from app.database import engine

STATEMENTS = [
    "ALTER TABLE tare_weight_settings ADD COLUMN IF NOT EXISTS grade_type VARCHAR(20) NOT NULL DEFAULT 'HAND'",
    "ALTER TABLE tare_weight_settings ADD COLUMN IF NOT EXISTS category VARCHAR(30) NOT NULL DEFAULT 'REGULAR'",
    "ALTER TABLE tare_weight_settings ADD COLUMN IF NOT EXISTS film_width_mm INTEGER",
    "CREATE INDEX IF NOT EXISTS ix_tare_weight_settings_grade_type ON tare_weight_settings (grade_type)",
    "CREATE INDEX IF NOT EXISTS ix_tare_weight_settings_category ON tare_weight_settings (category)",
    "CREATE INDEX IF NOT EXISTS ix_tare_weight_settings_film_width_mm ON tare_weight_settings (film_width_mm)",
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_tare_weight_settings_effective_active
    ON tare_weight_settings (grade_type, category, film_width_mm, core_size_mm)
    WHERE is_active = true AND film_width_mm IS NOT NULL
    """,
    "ALTER TABLE production_records ADD COLUMN IF NOT EXISTS machine_plu_name VARCHAR(500) NOT NULL DEFAULT ''",
    "ALTER TABLE production_records ADD COLUMN IF NOT EXISTS grade_type VARCHAR(20) NOT NULL DEFAULT ''",
    "ALTER TABLE production_records ADD COLUMN IF NOT EXISTS category VARCHAR(30) NOT NULL DEFAULT ''",
    "ALTER TABLE production_records ADD COLUMN IF NOT EXISTS film_width_mm INTEGER",
    "ALTER TABLE production_records ADD COLUMN IF NOT EXISTS tare_source VARCHAR(20) NOT NULL DEFAULT ''",
    "CREATE INDEX IF NOT EXISTS ix_production_records_machine_plu_name ON production_records (machine_plu_name)",
    "CREATE INDEX IF NOT EXISTS ix_production_records_grade_type ON production_records (grade_type)",
    "CREATE INDEX IF NOT EXISTS ix_production_records_category ON production_records (category)",
    "CREATE INDEX IF NOT EXISTS ix_production_records_film_width_mm ON production_records (film_width_mm)",
]

_NUMERIC_SIZE_RE = re.compile(r"^\s*(\d+)\s*(?:mm)?\s*$", re.I)
_CATEGORY_RE = re.compile(r"(MAXION|SP|PRK)", re.I)


def _film_width(size: str | None) -> int | None:
    match = _NUMERIC_SIZE_RE.match(size or "")
    return int(match.group(1)) if match else None


def _category(size: str | None) -> str:
    """Mirrors weighing_service.parse_sticker_size (MAXION / MAXON aliases)."""
    key = re.sub(r"[^A-Z0-9]", "", (size or "").upper())
    if "MAXION" in key or "MAXON" in key:
        return "MAXION"
    if key.endswith("SP") or "SIDDHART" in key:
        return "SP"
    if "PRK" in key:  # PRK / P.R.K. / PRK.
        return "PRINTING"
    return "REGULAR"


def _grade_type(grade: str | None, product: str = "") -> str:
    """Mirrors weighing_service.derive_grade_type.

    An absent grade keeps the legacy HAND/REGULAR behaviour; only a non-empty
    unrecognized grade is UNKNOWN (held for manual review).
    """
    g = (grade or "").strip().lower()
    p = (product or "").lower()
    if g in {"mg", "m/g", "machine", "machine grade"} or "machine grade" in p:
        return "MACHINE"
    if g in {"hg", "h/g", "hand", "hand grade", "higher"} or "hand grade" in p:
        return "HAND"
    if not g:
        return "HAND"
    return "UNKNOWN"


def run() -> None:
    """Apply the prepared migration. Call explicitly only (never on import)."""
    if engine.dialect.name != "postgresql":
        raise RuntimeError(
            "This migration targets PostgreSQL. SQLite tests build schema from models."
        )
    with engine.begin() as conn:
        for statement in STATEMENTS:
            conn.execute(text(statement))

        # Backfill existing plain numeric tare settings safely as HAND / REGULAR.
        rows = conn.execute(text(
            "SELECT id, size, core_size_mm, grade_type, category, film_width_mm "
            "FROM tare_weight_settings ORDER BY id"
        )).fetchall()
        now = datetime.utcnow()
        # Guard the new partial unique index: if two legacy numeric settings
        # share (width, core), leave the later one's film_width_mm NULL so the
        # index excludes it. find_tare_setting still resolves it by parsing the
        # stored size text, so no existing tare lookup is lost.
        seen_keys: set[tuple[int, int | None]] = set()
        for row in rows:
            width = _film_width(row.size)
            if width is None or _CATEGORY_RE.search(row.size or ""):
                continue
            core = row.core_size_mm
            if (width, core) in seen_keys:
                continue
            seen_keys.add((width, core))
            if row.film_width_mm is not None and row.grade_type and row.category:
                continue
            conn.execute(text("""
                UPDATE tare_weight_settings
                   SET grade_type = 'HAND', category = 'REGULAR',
                       film_width_mm = :width, updated_by = 'migration', updated_at = :now
                 WHERE id = :id
                   AND film_width_mm IS NULL
            """), {"width": width, "now": now, "id": row.id})

        # Verified Machine Grade setting: 500 / 12 / 1.2 kg. Use a distinct
        # original size text so the legacy (size, core) unique constraint is
        # respected; effective lookup uses grade_type/category/film_width/core.
        conn.execute(text("""
            INSERT INTO tare_weight_settings
              (size, core_size_mm, tare_weight, uom, is_active, notes, grade_type,
               category, film_width_mm, created_by, updated_by, created_at, updated_at)
            SELECT '500 MACHINE', 12, 1.2, 'kg', true,
                   'Verified Machine Grade setting', 'MACHINE', 'REGULAR', 500,
                   'migration', 'migration', :now, :now
            WHERE NOT EXISTS (
              SELECT 1 FROM tare_weight_settings
               WHERE grade_type = 'MACHINE' AND category = 'REGULAR'
                 AND film_width_mm = 500 AND core_size_mm = 12 AND is_active = true
            )
        """), {"now": now})

        # Backfill display/audit metadata from the original raw payload. No
        # tare/net recalculation is performed here.
        records = conn.execute(text("""
            SELECT pr.id, pr.product_name, pr.size, pr.tare_weight,
                   wt.raw_payload
            FROM production_records pr
            LEFT JOIN weighing_transactions wt ON wt.id = pr.machine_transaction_id
            ORDER BY pr.id
        """)).fetchall()
        for rec in records:
            raw = {}
            try:
                raw = json.loads(rec.raw_payload or "{}")
            except (TypeError, ValueError):
                raw = {}
            sticker = str(raw.get("product") or raw.get("product_name") or rec.product_name or "").strip()
            size = str(raw.get("size") or rec.size or "").strip()
            width = re.match(r"\s*(\d+)", size)
            width = int(width.group(1)) if width else None
            conn.execute(text("""
                UPDATE production_records
                   SET machine_plu_name = COALESCE(NULLIF(:sticker, ''), product_name),
                       grade_type = :grade_type,
                       category = :category,
                       film_width_mm = :width,
                       tare_source = CASE
                         WHEN tare_weight IS NOT NULL AND tare_source = '' THEN 'LEGACY'
                         ELSE tare_source
                       END
                 WHERE id = :id
                   AND (machine_plu_name = '' OR grade_type = '' OR category = '' OR film_width_mm IS NULL)
            """), {
                "sticker": sticker,
                "grade_type": _grade_type(
                    str(raw.get("grade") or ""),
                    str(raw.get("product") or raw.get("product_name") or ""),
                ),
                "category": _category(size),
                "width": width,
                "id": rec.id,
            })


if __name__ == "__main__":
    run()
    print("Stretch Film category/tare additive migration applied.")
