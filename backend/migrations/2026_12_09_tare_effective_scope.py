"""Additive migration: retire the obsolete (size, core_size_mm) unique rule.

STATUS: PREPARED ONLY. Importing this module does NOTHING; call run() explicitly
after review (and after a Cloud SQL backup):

    cd backend
    python -m migrations.2026_12_09_tare_effective_scope

PROBLEM
-------
The legacy unique rule ``uq_tare_weight_settings_size_core`` on
``(size, core_size_mm)`` predates the grade_type / category columns added by
``2026_12_05_stretch_tare_categories.py``. A Machine (or Maxion/SP) row that
reuses the same printed Film Size text as an existing Hand Grade row (e.g.
``size='500'``, ``core_size_mm=8``) passes the grade-aware duplicate check but
violates the legacy rule, producing an unhandled IntegrityError -> HTTP 500.

The intended rule is ALREADY enforced by the partial unique index
``uq_tare_weight_settings_effective_active`` on
``(grade_type, category, film_width_mm, core_size_mm)`` for active, non-null
width rows. This migration removes only the obsolete rule and re-asserts the
effective index (idempotent).

DATA SAFETY
-----------
  * NO INSERT / UPDATE / DELETE of any business row.
  * No column is added, altered or dropped.
  * Existing tare settings, tare weights, production records, gross/tare/net
    weights and stock movements are untouched.
  * Handles both shapes of the legacy rule: a UNIQUE CONSTRAINT (fresh DB built
    from models) and a UNIQUE INDEX (production DB built by the 2026_11_27
    migration).
  * Genuine duplicates (same grade/category/width/core) are still rejected by
    the effective index and by weighing_service.tare_setting_exists().

Rollback: re-create the legacy index only if no two rows share (size, core).
"""
from __future__ import annotations

from sqlalchemy import text

from app.database import engine

STATEMENTS = [
    # 1. Drop the obsolete (size, core_size_mm) uniqueness rule, whichever
    #    shape it has in this database.
    """
    DO $$
    BEGIN
      IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'uq_tare_weight_settings_size_core'
          AND conrelid = 'tare_weight_settings'::regclass
          AND contype = 'u'
      ) THEN
        ALTER TABLE tare_weight_settings
          DROP CONSTRAINT uq_tare_weight_settings_size_core;
      ELSIF EXISTS (
        SELECT 1 FROM pg_indexes
        WHERE schemaname = current_schema()
          AND indexname = 'uq_tare_weight_settings_size_core'
      ) THEN
        DROP INDEX uq_tare_weight_settings_size_core;
      END IF;
    END $$;
    """,
    # 2. Assert the intended grade/category/width/core rule (idempotent).
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_tare_weight_settings_effective_active
    ON tare_weight_settings (grade_type, category, film_width_mm, core_size_mm)
    WHERE is_active = true AND film_width_mm IS NOT NULL
    """,
]


def run() -> None:
    """Apply the prepared migration. Call explicitly only (never on import)."""
    if engine.dialect.name != "postgresql":
        raise RuntimeError(
            "This migration targets PostgreSQL. SQLite tests build the schema "
            "directly from the SQLAlchemy models."
        )
    with engine.begin() as conn:
        for statement in STATEMENTS:
            conn.execute(text(statement))


if __name__ == "__main__":
    run()
    print("Tare effective-scope migration applied.")
