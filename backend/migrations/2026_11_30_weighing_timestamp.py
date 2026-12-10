"""Additive migration: exact weighing date/time provenance and weight snapshots.

STATUS: PREPARED ONLY.
    Importing this module does NOTHING. Nothing wires it into application
    startup. Execute it explicitly and manually, after review:

        cd backend
        python -m migrations.2026_11_30_weighing_timestamp

Target: an existing PostgreSQL database (uses the engine from app.database /
root .env). Fresh databases already receive this schema from SQLAlchemy
Base.metadata.create_all() in app/models.py.

DATA SAFETY:
  * NO INSERT / UPDATE / DELETE of any business row.
  * Existing rows keep NULL weighed_at. The UI shows no invented timestamp for
    them; only NEW transactions carry anchored machine/Bridge receive time.
  * Timestamps are stored as UTC-naive TIMESTAMP, matching existing ERP columns.
  * IST dates/times are display-only (Asia/Kolkata, fixed +05:30).
  * No sync/API submission time ever overwrites weighed_at.

Rollback note: dropping these additive columns discards historical provenance.
Take a backup first.
"""
from __future__ import annotations

from sqlalchemy import text

from app.database import engine

# Each statement is idempotent and safe to re-run.
STATEMENTS = [
    "ALTER TABLE weighing_transactions ADD COLUMN IF NOT EXISTS weighed_at TIMESTAMP",
    "ALTER TABLE weighing_transactions ADD COLUMN IF NOT EXISTS weighed_at_source VARCHAR(30)",
    "ALTER TABLE weighing_transactions ADD COLUMN IF NOT EXISTS production_date DATE",
    "ALTER TABLE weighing_transactions ADD COLUMN IF NOT EXISTS gross_weight DOUBLE PRECISION",
    "ALTER TABLE weighing_transactions ADD COLUMN IF NOT EXISTS tare_weight DOUBLE PRECISION",
    "ALTER TABLE weighing_transactions ADD COLUMN IF NOT EXISTS net_weight DOUBLE PRECISION",
    "ALTER TABLE production_records ADD COLUMN IF NOT EXISTS weighed_at TIMESTAMP",
    "ALTER TABLE production_records ADD COLUMN IF NOT EXISTS weighed_at_source VARCHAR(30)",

    "CREATE INDEX IF NOT EXISTS ix_weighing_transactions_weighed_at "
    "ON weighing_transactions (weighed_at)",
    "CREATE INDEX IF NOT EXISTS ix_weighing_transactions_weighed_at_source "
    "ON weighing_transactions (weighed_at_source)",
    "CREATE INDEX IF NOT EXISTS ix_weighing_transactions_production_date "
    "ON weighing_transactions (production_date)",
    "CREATE INDEX IF NOT EXISTS ix_production_records_weighed_at "
    "ON production_records (weighed_at)",
    "CREATE INDEX IF NOT EXISTS ix_production_records_weighed_at_source "
    "ON production_records (weighed_at_source)",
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
    print("Weighing timestamp additive migration applied.")
