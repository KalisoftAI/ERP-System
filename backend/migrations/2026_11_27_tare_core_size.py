"""Additive migration: Tare Weight Settings keyed by (Film Size + Core Size).

STATUS: PREPARED ONLY.
    Importing this module does NOTHING. Nothing wires it into application
    startup. Execute it explicitly and manually, after review:

        cd backend
        python -m migrations.2026_11_27_tare_core_size

Target: an existing PostgreSQL database (uses the engine from app.database /
root .env). Fresh databases already receive this schema from SQLAlchemy
Base.metadata.create_all() in app/models.py.

DATA SAFETY:
  * NO INSERT / UPDATE / DELETE of any business row.
  * Existing tare settings keep their size and tare_weight values; they become
    legacy rows with core_size_mm = NULL, usable only when a transaction has
    no core size. They are never used as a fallback for a known core.
  * 8 mm core tare information is PENDING. No 8 mm value is seeded here, and no
    zero / other-core fallback is created.
  * The old single-column UNIQUE constraint on tare_weight_settings(size) is
    metadata only — dropping it touches no row. A two-key uniqueness rule
    replaces it.

Rollback note: do not restore the legacy single-column UNIQUE if rows with the
same size but different cores have since been added. Take a backup first.
"""
from __future__ import annotations

from sqlalchemy import text

from app.database import engine

# Each statement is idempotent and safe to re-run.
STATEMENTS = [
    # 1. New nullable columns. NULL means "no core dimension supplied" — it is
    #    never interpreted as 0 or as another core size.
    "ALTER TABLE tare_weight_settings ADD COLUMN IF NOT EXISTS core_size_mm INTEGER",
    "ALTER TABLE production_records ADD COLUMN IF NOT EXISTS core_size_mm INTEGER",

    # 2. Release the legacy single-column UNIQUE on tare_weight_settings.size
    #    (one film size may now have several core-size rows). Only unique
    #    constraints/indexes that involve size ALONE are removed.
    """
    DO $$
    DECLARE r RECORD;
    BEGIN
        FOR r IN
            SELECT con.conname AS cname
            FROM pg_constraint con
            JOIN pg_class t ON t.oid = con.conrelid
            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(con.conkey)
            WHERE t.relname = 'tare_weight_settings'
              AND con.contype = 'u'
              AND array_length(con.conkey, 1) = 1
              AND a.attname = 'size'
        LOOP
            EXECUTE format('ALTER TABLE tare_weight_settings DROP CONSTRAINT %I', r.cname);
        END LOOP;

        FOR r IN
            SELECT indexname AS iname
            FROM pg_indexes
            WHERE schemaname = current_schema()
              AND tablename = 'tare_weight_settings'
              AND indexdef ILIKE '%UNIQUE%'
              AND indexdef ILIKE '%(size)%'
              AND indexdef NOT ILIKE '%core_size_mm%'
        LOOP
            EXECUTE format('DROP INDEX IF EXISTS %I', r.iname);
        END LOOP;
    END $$;
    """,

    # 3. Plain (non-unique) search indexes.
    "CREATE INDEX IF NOT EXISTS ix_tare_weight_settings_size "
    "ON tare_weight_settings (size)",
    "CREATE INDEX IF NOT EXISTS ix_tare_weight_settings_core_size_mm "
    "ON tare_weight_settings (core_size_mm)",
    "CREATE INDEX IF NOT EXISTS ix_production_records_core_size_mm "
    "ON production_records (core_size_mm)",

    # 4. New two-key uniqueness. PostgreSQL treats NULLs as distinct, so legacy
    #    NULL-core rows survive. weighing_service.tare_setting_exists() enforces
    #    the same rule for normalized case/whitespace variants.
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_tare_weight_settings_size_core "
    "ON tare_weight_settings (size, core_size_mm)",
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
    print("Tare (Film Size + Core Size) additive migration applied.")
