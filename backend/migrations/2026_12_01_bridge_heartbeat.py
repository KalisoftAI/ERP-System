r"""Additive migration: standalone Windows Bridge heartbeat table.

STATUS: PREPARED ONLY.
    Importing this module does NOTHING. Nothing wires it into application
    startup. Execute it explicitly and manually, after review AND backup:

        cd backend
        python -m migrations.2026_12_01_bridge_heartbeat

    NOTE: app startup already runs Base.metadata.create_all(), which creates
    this brand-new table idempotently on the next deploy. This script exists
    so the schema change can be reviewed and applied explicitly if preferred.

Target: an existing PostgreSQL database (uses the engine from app.database /
root .env). Fresh databases already receive this schema from SQLAlchemy
Base.metadata.create_all() in app/models.py.

DATA SAFETY:
  * CREATE TABLE IF NOT EXISTS only — no INSERT / UPDATE / DELETE.
  * The table stores monitoring metadata only: no credentials, no raw
    weighing frames, no transaction payloads.
  * One current row per bridge_id (UNIQUE), upserted by the heartbeat API.

Read-only verification (psql), after applying:

    \d bridge_heartbeats
    SELECT bridge_id, bridge_version, last_heartbeat_at, service_running,
           tcp_listener_running, tcp_port, queue_pending, queue_failed
    FROM bridge_heartbeats;
"""
from __future__ import annotations

from sqlalchemy import text

from app.database import engine

# Each statement is idempotent and safe to re-run.
STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS bridge_heartbeats (
        id SERIAL PRIMARY KEY,
        bridge_id VARCHAR(80) NOT NULL,
        bridge_version VARCHAR(40) NOT NULL DEFAULT '',
        last_heartbeat_at TIMESTAMP NOT NULL,
        service_running BOOLEAN NOT NULL DEFAULT FALSE,
        tcp_listener_running BOOLEAN NOT NULL DEFAULT FALSE,
        tcp_host VARCHAR(60) NOT NULL DEFAULT '',
        tcp_port INTEGER NOT NULL DEFAULT 0,
        connected_client_ips TEXT NOT NULL DEFAULT '[]',
        last_frame_received_at TIMESTAMP,
        last_weight_received_at TIMESTAMP,
        last_erp_sync_at TIMESTAMP,
        queue_pending INTEGER NOT NULL DEFAULT 0,
        queue_in_flight INTEGER NOT NULL DEFAULT 0,
        queue_failed INTEGER NOT NULL DEFAULT 0,
        queue_review INTEGER NOT NULL DEFAULT 0,
        queue_total INTEGER NOT NULL DEFAULT 0,
        created_at TIMESTAMP NOT NULL DEFAULT NOW(),
        updated_at TIMESTAMP NOT NULL DEFAULT NOW()
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_bridge_heartbeats_bridge_id "
    "ON bridge_heartbeats (bridge_id)",
    "CREATE INDEX IF NOT EXISTS ix_bridge_heartbeats_last_heartbeat_at "
    "ON bridge_heartbeats (last_heartbeat_at)",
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
    print("Bridge heartbeat additive migration applied.")
