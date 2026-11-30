"""Durable local SQLite queue for the standalone Bridge.

A complete raw frame is committed here BEFORE any HTTPS forwarding is attempted.
The ERP transaction UID is the primary key, so replaying a frame cannot create a
second local queue item or a second ERP transaction.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


PENDING = "PENDING"
IN_FLIGHT = "IN_FLIGHT"
ACKED = "ACKED"
ACKED_DUPLICATE = "ACKED_DUPLICATE"
ACKED_DRY_RUN = "ACKED_DRY_RUN"
FAILED_REVIEW = "FAILED_REVIEW"
PARSE_FAILED_REVIEW = "PARSE_FAILED_REVIEW"

TERMINAL_STATUSES = (ACKED, ACKED_DUPLICATE, ACKED_DRY_RUN)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _plus_seconds(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(
        timespec="milliseconds"
    )


class QueueStore:
    """Small transactional queue with restart recovery and retry state."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._create_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        # FULL keeps committed queue rows across power loss, not just process
        # crashes. The queue is the only local durability boundary, so speed is
        # deliberately secondary to not losing a received weighing job.
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        """Commit/rollback and always close the connection (Windows-safe)."""
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _create_schema(self) -> None:
        with self._session() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    uid TEXT PRIMARY KEY,
                    raw_frame BLOB NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '',
                    parser_version TEXT NOT NULL DEFAULT '',
                    machine_id TEXT NOT NULL DEFAULT '',
                    source_ip TEXT NOT NULL DEFAULT '',
                    received_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at TEXT NOT NULL,
                    last_attempt_at TEXT,
                    last_http_status INTEGER,
                    last_response TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    acked_at TEXT,
                    erp_status TEXT NOT NULL DEFAULT '',
                    duplicate_count INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_queue_status_next "
                "ON transactions (status, next_attempt_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_queue_received "
                "ON transactions (received_at)"
            )

    def enqueue(
        self, *, uid: str, raw_frame: bytes, payload: dict[str, Any] | None,
        parser_version: str, machine_id: str, source_ip: str,
        parse_error: str = "",
    ) -> str:
        """Insert a new frame. Returns ``inserted`` or ``duplicate``."""
        now = utc_now()
        if payload is None:
            status = PARSE_FAILED_REVIEW
            payload_json = ""
            error = parse_error[:2000]
        else:
            status = PENDING
            payload_json = json.dumps(payload, default=str)
            error = ""
        with self._session() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO transactions (
                        uid, raw_frame, payload_json, parser_version, machine_id,
                        source_ip, received_at, status, next_attempt_at,
                        last_error, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (uid, raw_frame, payload_json, parser_version, machine_id,
                     source_ip, now, status, now, error, now),
                )
                return "inserted"
            except sqlite3.IntegrityError:
                conn.execute(
                    "UPDATE transactions SET duplicate_count = duplicate_count + 1, "
                    "updated_at = ? WHERE uid = ?", (now, uid)
                )
                return "duplicate"

    def reset_in_flight(self) -> int:
        """Return in-flight items to PENDING after a crash or service restart."""
        now = utc_now()
        with self._session() as conn:
            cur = conn.execute(
                "UPDATE transactions SET status = ?, next_attempt_at = ?, "
                "updated_at = ?, last_error = CASE WHEN last_error = '' "
                "THEN 'Recovered after Bridge restart' ELSE last_error END "
                "WHERE status = ?",
                (PENDING, now, now, IN_FLIGHT),
            )
            return int(cur.rowcount or 0)

    def claim_next(self) -> dict[str, Any] | None:
        now = utc_now()
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                f"SELECT * FROM transactions WHERE status = ? AND next_attempt_at <= ? "
                f"ORDER BY received_at ASC LIMIT 1",
                (PENDING, now),
            ).fetchone()
            if row is None:
                conn.commit()
                return None
            conn.execute(
                "UPDATE transactions SET status = ?, updated_at = ? WHERE uid = ?",
                (IN_FLIGHT, now, row["uid"]),
            )
            conn.commit()
            return dict(row)

    def mark_acked(self, uid: str, *, erp_status: str, http_status: int,
                   response: str) -> None:
        now = utc_now()
        with self._session() as conn:
            conn.execute(
                "UPDATE transactions SET status = ?, erp_status = ?, "
                "last_http_status = ?, last_response = ?, last_error = '', "
                "acked_at = ?, updated_at = ? WHERE uid = ?",
                (ACKED, erp_status[:80], http_status, response[:4000], now, now, uid),
            )

    def mark_duplicate(self, uid: str, *, erp_status: str, http_status: int,
                       response: str) -> None:
        now = utc_now()
        with self._session() as conn:
            conn.execute(
                "UPDATE transactions SET status = ?, erp_status = ?, "
                "last_http_status = ?, last_response = ?, last_error = '', "
                "acked_at = ?, updated_at = ? WHERE uid = ?",
                (ACKED_DUPLICATE, erp_status[:80], http_status,
                 response[:4000], now, now, uid),
            )

    def mark_dry_run(self, uid: str) -> None:
        now = utc_now()
        with self._session() as conn:
            conn.execute(
                "UPDATE transactions SET status = ?, erp_status = ?, "
                "last_error = '', acked_at = ?, updated_at = ? WHERE uid = ?",
                (ACKED_DRY_RUN, "DRY_RUN", now, now, uid),
            )

    def mark_failed_review(self, uid: str, *, erp_status: str,
                           http_status: int | None, response: str,
                           error: str) -> None:
        now = utc_now()
        with self._session() as conn:
            conn.execute(
                "UPDATE transactions SET status = ?, erp_status = ?, "
                "last_http_status = ?, last_response = ?, last_error = ?, "
                "updated_at = ? WHERE uid = ?",
                (FAILED_REVIEW, erp_status[:80], http_status,
                 response[:4000], error[:2000], now, uid),
            )

    def mark_retry(self, uid: str, *, attempts: int, delay: float,
                   http_status: int | None, response: str, error: str) -> None:
        now = utc_now()
        with self._session() as conn:
            conn.execute(
                "UPDATE transactions SET status = ?, attempts = ?, "
                "next_attempt_at = ?, last_attempt_at = ?, last_http_status = ?, "
                "last_response = ?, last_error = ?, updated_at = ? WHERE uid = ?",
                (PENDING, attempts, _plus_seconds(delay), now, http_status,
                 response[:4000], error[:2000], now, uid),
            )

    def requeue(
        self, uid: str, *, payload: dict[str, Any] | None = None,
        parser_version: str = "",
    ) -> bool:
        """Return a row to PENDING.

        A parse-failed row has no payload. It cannot be safely requeued until a
        caller reparses ``raw_frame`` and supplies ``payload``. This prevents an
        endless retry loop that never sends anything to ERP.
        """
        row = self.get(uid)
        if row is None:
            return False
        now = utc_now()
        if row["payload_json"]:
            payload_json = row["payload_json"]
        elif payload is not None:
            payload_json = json.dumps(payload, default=str)
        else:
            return False

        with self._session() as conn:
            if parser_version or payload is not None:
                cur = conn.execute(
                    "UPDATE transactions SET status = ?, payload_json = ?, "
                    "parser_version = ?, attempts = 0, next_attempt_at = ?, "
                    "last_error = '', updated_at = ? WHERE uid = ?",
                    (PENDING, payload_json,
                     parser_version or row["parser_version"], now, now, uid),
                )
            else:
                cur = conn.execute(
                    "UPDATE transactions SET status = ?, next_attempt_at = ?, "
                    "attempts = 0, last_error = '', updated_at = ? WHERE uid = ?",
                    (PENDING, now, now, uid),
                )
            return bool(cur.rowcount)

    def purge_terminal(self, *, retention_days: int = 30,
                       retention_max_rows: int = 10000) -> dict[str, int]:
        """Delete only acknowledged terminal rows.

        Review rows are never removed automatically. ``retention_days <= 0``
        disables age-based cleanup; ``retention_max_rows <= 0`` disables the
        row-count cap.
        """
        deleted_by_age = 0
        deleted_by_count = 0
        placeholders = ",".join("?" for _ in TERMINAL_STATUSES)
        with self._session() as conn:
            if retention_days > 0:
                cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days))
                cur = conn.execute(
                    f"DELETE FROM transactions WHERE status IN ({placeholders}) "
                    "AND acked_at IS NOT NULL AND acked_at < ?",
                    (*TERMINAL_STATUSES, cutoff.isoformat(timespec="milliseconds")),
                )
                deleted_by_age = int(cur.rowcount or 0)

            if retention_max_rows > 0:
                total = int(conn.execute(
                    "SELECT COUNT(*) FROM transactions"
                ).fetchone()[0])
                if total > retention_max_rows:
                    excess = total - retention_max_rows
                    rows = conn.execute(
                        f"SELECT uid FROM transactions WHERE status IN ({placeholders}) "
                        "ORDER BY COALESCE(acked_at, updated_at) ASC LIMIT ?",
                        (*TERMINAL_STATUSES, excess),
                    ).fetchall()
                    if rows:
                        conn.executemany(
                            "DELETE FROM transactions WHERE uid = ?",
                            [(row["uid"],) for row in rows],
                        )
                        deleted_by_count = len(rows)

            remaining = int(conn.execute(
                "SELECT COUNT(*) FROM transactions"
            ).fetchone()[0])
        return {
            "deleted_by_age": deleted_by_age,
            "deleted_by_count": deleted_by_count,
            "remaining": remaining,
        }

    def get(self, uid: str) -> dict[str, Any] | None:
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM transactions WHERE uid = ?", (uid,)
            ).fetchone()
            return dict(row) if row else None

    def stats(self) -> dict[str, Any]:
        with self._session() as conn:
            counts = {
                row["status"]: row["n"]
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS n FROM transactions GROUP BY status"
                )
            }
            oldest = conn.execute(
                "SELECT received_at FROM transactions WHERE status IN (?, ?) "
                "ORDER BY received_at ASC LIMIT 1", (PENDING, IN_FLIGHT)
            ).fetchone()
        oldest_seconds: float | None = None
        if oldest:
            received = datetime.fromisoformat(oldest["received_at"])
            if received.tzinfo is None:
                received = received.replace(tzinfo=timezone.utc)
            oldest_seconds = max(
                0.0, (datetime.now(timezone.utc) - received).total_seconds()
            )
        return {
            "counts": counts,
            "total": sum(counts.values()),
            "oldest_pending_seconds": oldest_seconds,
        }
