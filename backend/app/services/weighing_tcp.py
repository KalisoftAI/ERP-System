"""TCP receiver for the Galaxy BS44 -> USR-TCP232-302 print stream.

The converter is configured as a TCP client connecting to this server
(default 192.168.0.201:8234). The weighing machine itself is untouched: it
keeps weighing and printing; the ERP only *receives* a copy of the print job.

Design rules:
  * one TCP connection == one ``TspFrameBuffer`` (chunks may split mid-command);
  * a complete job is delimited by ``<xpml><end/></xpml>``;
  * parsing and business ingestion reuse the existing TSPL parser and
    ``weighing_service.ingest_weighing_transaction`` — no parallel stock logic;
  * the printed BARCODE payload is never used as a transaction id;
  * the listener is created only when explicitly started (API call or the
    opt-in ``WEIGHING_TCP_ENABLED=true`` startup flag + TCP_IP DB config);
  * raw jobs are only written to a file when ``WEIGHING_TCP_RAW_LOG_PATH`` is
    configured; hex is capped per frame.

This module never runs on import. It owns no database session: each received
frame opens its own short-lived session from the supplied session factory.
"""
from __future__ import annotations

import logging
import socket
import threading
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..config import settings
from ..database import SessionLocal
from ..models import MachineConnection
from ..schemas import WeighingTransactionIn
from . import machine_integration as mi
from . import weighing_service as ws
from .tspl_parser import (
    DEFAULT_ENCODING, DEFAULT_MACHINE_ID, FrameTooLargeError,
    TspFrameBuffer, make_transaction_id, parse_frame,
)

log = logging.getLogger(__name__)

CHUNK_BYTES = 4096
BACKLOG = 8


class WeighingTcpReceiver:
    """Threaded TCP server that turns print jobs into weighing transactions."""

    def __init__(
        self,
        *,
        host: Optional[str] = None,
        port: Optional[int] = None,
        encoding: Optional[str] = None,
        max_frame_bytes: Optional[int] = None,
        idle_timeout: Optional[float] = None,
        raw_log_path: Optional[str] = None,
        log_hex_bytes: Optional[int] = None,
        session_factory: sessionmaker = SessionLocal,
        process_payload: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
    ):
        self.host = host if host is not None else settings.WEIGHING_TCP_HOST
        self.port = int(port if port is not None else settings.WEIGHING_TCP_PORT)
        self.encoding = encoding or settings.WEIGHING_TCP_ENCODING or DEFAULT_ENCODING
        self.max_frame_bytes = int(
            max_frame_bytes if max_frame_bytes is not None
            else settings.WEIGHING_TCP_MAX_FRAME_BYTES
        )
        self.idle_timeout = float(
            idle_timeout if idle_timeout is not None
            else settings.WEIGHING_TCP_IDLE_TIMEOUT_SECONDS
        )
        self.raw_log_path = str(
            raw_log_path if raw_log_path is not None
            else settings.WEIGHING_TCP_RAW_LOG_PATH
        )
        self.log_hex_bytes = int(
            log_hex_bytes if log_hex_bytes is not None
            else settings.WEIGHING_TCP_LOG_HEX_BYTES
        )
        self.session_factory = session_factory
        self._process_payload_hook = process_payload

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._server: Optional[socket.socket] = None
        self._accept_thread: Optional[threading.Thread] = None
        self._clients: set[socket.socket] = set()
        self._stats = {
            "chunks_received": 0,
            "frames_received": 0,
            "processed": 0,
            "failed": 0,
            "duplicates": 0,
            "parse_errors": 0,
            "incomplete_dropped": 0,
        }
        self._last_activity: Optional[str] = None
        self._last_peer: Optional[str] = None
        self._last_error: str = ""
        self._recent: deque[str] = deque(maxlen=10)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> dict[str, Any]:
        """Bind and start listening. Safe to call twice (returns current state)."""
        with self._lock:
            if self._server is not None:
                return self.status()
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((self.host, self.port))
                sock.listen(BACKLOG)
                sock.settimeout(0.5)
            except OSError as exc:
                sock.close()
                message = f"Cannot bind TCP receiver on {self.host}:{self.port}: {exc}"
                with self._lock:
                    self._last_error = message
                log.error(message)
                raise RuntimeError(message) from exc

            self.port = sock.getsockname()[1]   # resolves port 0 in tests
            self._server = sock
            self._stop.clear()
            self._accept_thread = threading.Thread(
                target=self._accept_loop, name="weighing-tcp-accept", daemon=True
            )
            self._accept_thread.start()
            log.info("Weighing TCP receiver listening on %s:%s", self.host, self.port)
        return self.status()

    def stop(self) -> dict[str, Any]:
        """Stop listening and close connected clients. Safe to call repeatedly."""
        with self._lock:
            self._stop.set()
            server, thread = self._server, self._accept_thread
            self._server, self._accept_thread = None, None
            clients = list(self._clients)

        if server is not None:
            try:
                server.close()
            except OSError:
                pass
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                client.close()
            except OSError:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        return self.status()

    def status(self) -> dict[str, Any]:
        """Read-only snapshot for the Machine Integration status API."""
        with self._lock:
            return {
                "running": self._server is not None,
                "mode": "TCP_SERVER",
                "host": self.host,
                "port": self.port,
                "encoding": self.encoding,
                "max_frame_bytes": self.max_frame_bytes,
                "idle_timeout_seconds": self.idle_timeout,
                "active_connections": len(self._clients),
                "last_peer": self._last_peer,
                "last_activity_at": self._last_activity,
                "last_error": self._last_error,
                "raw_log_path": self.raw_log_path or "",
                "counters": dict(self._stats),
                "recent_events": list(self._recent),
                "note": (
                    "Opt-in receiver: the listener opens only when enabled by "
                    "WEIGHING_TCP_ENABLED and the saved connection type is TCP_IP "
                    "(or a manager starts it explicitly)."
                ),
            }

    # ------------------------------------------------------------------
    # Socket loops
    # ------------------------------------------------------------------
    def _accept_loop(self) -> None:
        server = self._server
        while not self._stop.is_set() and server is not None:
            try:
                client, address = server.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                self._record_error("TCP accept failed")
                continue

            with self._lock:
                self._clients.add(client)
            peer = f"{address[0]}:{address[1]}"
            log.info("Weighing TCP client connected: %s", peer)
            threading.Thread(
                target=self._client_loop, args=(client, peer),
                name="weighing-tcp-client", daemon=True,
            ).start()

    def _client_loop(self, client: socket.socket, peer: str) -> None:
        buffer = TspFrameBuffer(max_bytes=self.max_frame_bytes)
        try:
            client.settimeout(self.idle_timeout if self.idle_timeout > 0 else None)
            while not self._stop.is_set():
                try:
                    chunk = client.recv(CHUNK_BYTES)
                except socket.timeout:
                    log.info("Weighing TCP client idle timeout: %s", peer)
                    break
                except OSError:
                    break
                if not chunk:
                    break
                with self._lock:
                    self._stats["chunks_received"] += 1
                try:
                    frames = buffer.feed(chunk)
                except FrameTooLargeError as exc:
                    self._note(peer, f"FRAME_TOO_LARGE: {exc}")
                    continue
                for frame in frames:
                    self._handle_frame(frame, peer)
        finally:
            leftover = buffer.flush()
            if leftover:
                with self._lock:
                    self._stats["incomplete_dropped"] += 1
                log.warning(
                    "Discarding incomplete print job from %s (%d bytes, no end marker)",
                    peer, len(leftover),
                )
            with self._lock:
                self._clients.discard(client)
            try:
                client.close()
            except OSError:
                pass
            log.info("Weighing TCP client disconnected: %s", peer)

    # ------------------------------------------------------------------
    # Frame -> business transaction
    # ------------------------------------------------------------------
    def _handle_frame(self, raw: bytes, peer: str) -> None:
        with self._lock:
            self._stats["frames_received"] += 1
            self._last_activity = datetime.now(timezone.utc).isoformat()
            self._last_peer = peer
        self._write_raw_log(raw, peer)

        try:
            slip = parse_frame(raw, encoding=self.encoding, machine_id=DEFAULT_MACHINE_ID)
            payload = slip.to_payload(
                transaction_id=make_transaction_id(slip.machine_id, raw)
            )
            result = (self._process_payload_hook(payload) if self._process_payload_hook
                      else self.process_payload(payload))
            outcome = str(result.get("status", "FAILED"))
            counter = {
                ws.TXN_PROCESSED: "processed",
                ws.TXN_DUPLICATE: "duplicates",
                ws.TXN_FAILED: "failed",
            }.get(outcome, "failed")
            with self._lock:
                self._stats[counter] += 1
            self._note(
                peer,
                f"{outcome} box={slip.box_number} core={payload.get('core_size_mm')} "
                f"gross={slip.gross_weight} net={result.get('net_weight')}",
            )
        except Exception as exc:
            with self._lock:
                self._stats["parse_errors"] += 1
                self._last_error = f"{type(exc).__name__}: {exc}"[:1000]
            self._note(peer, f"PARSE_ERROR: {type(exc).__name__}: {exc}")
            log.exception("Could not process weighing TCP frame from %s", peer)

    def process_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Run one parsed job through the SAME business pipeline as the APIs."""
        transaction = WeighingTransactionIn(**payload)
        with self.session_factory() as db:
            connection = db.scalar(
                select(MachineConnection).order_by(MachineConnection.id).limit(1)
            )
            result = ws.ingest_weighing_transaction(
                db, transaction, source=ws.SOURCE_MACHINE,
                user_name="TCP Receiver / BS44",
            )
            if connection is not None:
                try:
                    mi.mark_seen(db, connection)
                except Exception as exc:                  # never discard a posted box
                    log.warning("Could not update machine last_seen_at: %s", exc)
            return {
                "ok": result["ok"],
                "status": result["status"],
                "duplicate": result["duplicate"],
                "error": result.get("error", ""),
                "net_weight": getattr(result.get("record"), "net_weight", None),
            }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _note(self, peer: str, message: str) -> None:
        line = f"{datetime.now(timezone.utc).strftime('%H:%M:%S')} {peer} {message}"
        with self._lock:
            self._recent.append(line)
        log.info("Weighing TCP: %s", line)

    def _record_error(self, message: str) -> None:
        with self._lock:
            self._last_error = message[:1000]
        log.error(message)

    def _write_raw_log(self, raw: bytes, peer: str) -> None:
        """Append an audit line; disabled unless a path was configured."""
        if not self.raw_log_path:
            return
        cap = max(0, self.log_hex_bytes)
        line = (
            f"{datetime.now(timezone.utc).isoformat()} peer={peer} bytes={len(raw)} "
            f"txid={make_transaction_id('BS44', raw)} "
            f"hex={raw[:cap].hex()}\n"
        )
        try:
            path = Path(self.raw_log_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError as exc:
            self._record_error(f"Raw frame log write failed: {exc}")


# Process-wide singleton used by the FastAPI startup hook and status API.
weighing_tcp_receiver = WeighingTcpReceiver()
