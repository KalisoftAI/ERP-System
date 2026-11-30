"""Top-level coordinator for the standalone Kalika Weighing Bridge."""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any

from . import __version__
from .config import BridgeConfig
from .forwarder import Forwarder
from .logging_setup import configure_logging
from .parser import make_transaction_id, parse_frame
from .queue import QueueStore
from .tcp_server import TcpReceiver


class WeighingBridge:
    """Receive frames, persist them, and forward them with retry."""

    def __init__(self, config: BridgeConfig, logger: logging.Logger | None = None):
        self.config = config
        self.log = logger or configure_logging(config.logging)
        self.store = QueueStore(config.queue.db_path)
        self.forwarder = Forwarder(config, self.store, self.log)
        self.tcp = TcpReceiver(
            config, self.log, on_frame=self.handle_frame,
            on_incomplete=self.handle_incomplete,
        )
        self._received = 0
        self._duplicates = 0
        self._parse_errors = 0
        self._counter_lock = threading.Lock()
        self._stop = threading.Event()

    def handle_frame(self, raw: bytes, peer: str,
                     received_at: datetime | None = None) -> None:
        """Persist a complete raw job first, then let the forwarder drain it.

        ``received_at`` is the TCP first-byte instant supplied by the receiver.
        It is only used when the sticker has no machine timestamp, and it is
        written into the payload ONCE — retries/recovery never regenerate it.
        """
        machine_id = (self.config.erp.bridge_id or "BS44").strip()
        uid = make_transaction_id(machine_id, raw)
        first_received_at = received_at or datetime.now(timezone.utc)
        payload: dict[str, Any] | None = None
        parse_error = ""
        try:
            slip = parse_frame(raw, encoding=self.config.server.encoding,
                               machine_id=machine_id)
            payload = slip.to_payload(transaction_id=uid)
            if payload is not None and not payload.get("weighed_at"):
                payload["weighed_at"] = first_received_at.isoformat()
                payload["weighed_at_source"] = "BRIDGE_RECEIVED"
        except Exception as exc:
            parse_error = f"{type(exc).__name__}: {exc}"
            with self._counter_lock:
                self._parse_errors += 1
            self.log.error("[%s] TSPL parse failed: %s", uid, parse_error)

        outcome = self.store.enqueue(
            uid=uid, raw_frame=raw, payload=payload,
            parser_version=__version__, machine_id=machine_id,
            source_ip=peer, parse_error=parse_error,
        )
        with self._counter_lock:
            self._received += 1
            if outcome == "duplicate":
                self._duplicates += 1
        if outcome == "duplicate":
            self.log.info("[%s] duplicate raw frame ignored locally", uid)
        else:
            self.log.info("[%s] queued %s bytes from %s", uid, len(raw), peer)

    def handle_incomplete(self, raw: bytes, peer: str) -> None:
        self.log.warning("Incomplete frame discarded from %s (%s bytes)", peer, len(raw))

    def start(self) -> dict[str, Any]:
        recovered = self.store.reset_in_flight()
        if recovered:
            self.log.info("Recovered %s in-flight queue item(s) after restart", recovered)
        purged = self.store.purge_terminal(
            retention_days=self.config.queue.retention_days,
            retention_max_rows=self.config.queue.retention_max_rows,
        )
        removed = purged["deleted_by_age"] + purged["deleted_by_count"]
        if removed:
            self.log.info("Purged %s acknowledged queue row(s) under retention policy",
                          removed)
        # Start local reception first: credential loading is lazy and must never
        # prevent raw frames from being persisted in the SQLite queue.
        self.tcp.start()
        self.forwarder.start()
        self.log.info("Kalika Weighing Bridge %s started", __version__)
        return self.status()

    def stop(self) -> dict[str, Any]:
        self.log.info("Stopping Kalika Weighing Bridge")
        self.tcp.stop()
        self.forwarder.stop()
        self._stop.set()
        return self.status()

    def status(self) -> dict[str, Any]:
        with self._counter_lock:
            received = self._received
            duplicates = self._duplicates
            parse_errors = self._parse_errors
        return {
            "version": __version__,
            "tcp": self.tcp.status(),
            "forwarder": self.forwarder.stats(),
            "queue": self.store.stats(),
            "received": received,
            "local_duplicates": duplicates,
            "parse_errors": parse_errors,
            "dry_run": self.config.queue.dry_run,
        }

    def run_forever(self) -> None:
        self.start()
        try:
            self._stop.wait()
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()
