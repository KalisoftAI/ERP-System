"""TCP receiver for the raw Galaxy BS44 / USR-TCP232-302 print stream."""
from __future__ import annotations

import inspect
import ipaddress
import logging
import socket
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable

from .config import BridgeConfig
from .parser import DualFrameBuffer

CHUNK_BYTES = 4096
BACKLOG = 8


class TcpReceiver:
    """Threaded TCP server with per-connection TSPL/XPML frame reassembly."""

    def __init__(
        self, config: BridgeConfig, logger: logging.Logger,
        on_frame: Callable[..., None],
        on_incomplete: Callable[[bytes, str], None] | None = None,
    ):
        self.config = config
        self.log = logger
        self.on_frame = on_frame
        self.on_incomplete = on_incomplete
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._clients: set[socket.socket] = set()
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._counters = {
            "connections": 0,
            "rejected_connections": 0,
            "frames_received": 0,
            "incomplete_dropped": 0,
            "oversized_incomplete_dropped": 0,
            "oversized_incomplete_bytes": 0,
            "parse_callback_errors": 0,
        }
        self._recent: deque[str] = deque(maxlen=25)
        self._last_peer = ""
        self._last_frame_at: datetime | None = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def port(self) -> int:
        if self._sock is None:
            return int(self.config.server.port)
        return int(self._sock.getsockname()[1])

    def _is_allowed(self, peer_ip: str) -> bool:
        try:
            address = ipaddress.ip_address(peer_ip)
        except ValueError:
            return False
        for entry in self.config.server.allowed_client_ips:
            try:
                if "/" in entry:
                    if address in ipaddress.ip_network(entry, strict=False):
                        return True
                elif address == ipaddress.ip_address(entry):
                    return True
            except ValueError:
                self.log.warning("Invalid allowed_client_ips entry: %s", entry)
        return False

    def _event(self, message: str) -> None:
        with self._lock:
            self._recent.append(message)

    def _call_on_frame(self, raw: bytes, peer: str, received_at: datetime) -> None:
        """Pass the frame's FIRST-received UTC instant to compatible callbacks.

        Two-argument callbacks used by older callers/tests keep working; the
        Bridge callback accepts the third argument and never derives it from
        completion or forwarding time.
        """
        try:
            params = list(inspect.signature(self.on_frame).parameters.values())
            accepts_time = (len(params) >= 3
                            or any(p.kind == inspect.Parameter.VAR_POSITIONAL
                                   for p in params))
        except (TypeError, ValueError):
            accepts_time = True
        if accepts_time:
            self.on_frame(raw, peer, received_at)
        else:
            self.on_frame(raw, peer)

    def start(self) -> dict[str, Any]:
        if self.running:
            return self.status()
        self._stop.clear()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.config.server.host, self.config.server.port))
        sock.listen(BACKLOG)
        sock.settimeout(0.5)
        self._sock = sock
        self._thread = threading.Thread(target=self._accept_loop, name="bridge-tcp",
                                        daemon=True)
        self._thread.start()
        self.log.info("TCP receiver listening on %s:%s", self.config.server.host, self.port)
        return self.status()

    def _accept_loop(self) -> None:
        while not self._stop.is_set() and self._sock is not None:
            try:
                client, address = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                self.log.exception("TCP accept failed")
                continue

            peer = f"{address[0]}:{address[1]}"
            if not self._is_allowed(address[0]):
                self.log.warning("Rejected TCP connection from %s (not allowlisted)", peer)
                with self._lock:
                    self._counters["rejected_connections"] += 1
                client.close()
                continue

            client.settimeout(self.config.server.idle_timeout_seconds or None)
            with self._lock:
                self._counters["connections"] += 1
                self._clients.add(client)
                self._last_peer = peer
            self._event(f"connected peer={peer}")
            thread = threading.Thread(target=self._client_loop, args=(client, peer),
                                      name=f"bridge-client-{address[1]}", daemon=True)
            thread.start()

    def _client_loop(self, client: socket.socket, peer: str) -> None:
        buffer = DualFrameBuffer(
            max_bytes=self.config.server.max_frame_bytes,
        )
        frame_started_at: datetime | None = None
        try:
            while not self._stop.is_set():
                try:
                    chunk = client.recv(CHUNK_BYTES)
                except socket.timeout:
                    self._event(f"idle_timeout peer={peer}")
                    break
                except OSError:
                    # Normal on Windows when stop() shuts down a connected
                    # socket, or when the converter closes its TCP session.
                    if not self._stop.is_set():
                        self._event(f"socket_closed peer={peer}")
                    break
                if not chunk:
                    break

                chunk_at = datetime.now(timezone.utc)
                if chunk and buffer.pending_bytes == 0:
                    # A new print job starts with this chunk. Keep this instant
                    # even if the frame completes several chunks later.
                    frame_started_at = chunk_at

                # feed_detailed returns complete frames even when the remaining
                # unterminated bytes exceed the configured limit. Process the
                # valid frames first, then account for the oversized tail.
                result = buffer.feed_detailed(chunk)
                for raw in result.frames:
                    received_at = frame_started_at or chunk_at
                    with self._lock:
                        self._counters["frames_received"] += 1
                        self._last_peer = peer
                        self._last_frame_at = received_at
                    self._event(f"frame peer={peer} bytes={len(raw)}")
                    try:
                        self._call_on_frame(raw, peer, received_at)
                    except Exception:
                        with self._lock:
                            self._counters["parse_callback_errors"] += 1
                        self.log.exception("[%s] frame callback failed", peer)
                    # Any later frame in this same chunk starts after this one.
                    frame_started_at = chunk_at

                if buffer.pending_bytes == 0 and not result.oversized_incomplete:
                    frame_started_at = None

                if result.oversized_incomplete:
                    raw = result.oversized_incomplete
                    with self._lock:
                        self._counters["oversized_incomplete_dropped"] += 1
                        self._counters["oversized_incomplete_bytes"] += len(raw)
                    self._event(
                        f"oversized_incomplete_dropped peer={peer} bytes={len(raw)}"
                    )
                    self.log.error(
                        "[%s] dropped oversized incomplete frame (%s bytes); "
                        "connection reset", peer, len(raw)
                    )
                    if self.on_incomplete:
                        try:
                            self.on_incomplete(raw, peer)
                        except Exception:
                            self.log.exception("[%s] incomplete callback failed", peer)
                    break
        finally:
            incomplete = buffer.flush()
            for raw in incomplete:
                with self._lock:
                    self._counters["incomplete_dropped"] += 1
                self._event(f"incomplete_dropped peer={peer} bytes={len(raw)}")
                self.log.warning("[%s] dropped incomplete frame (%s bytes)", peer, len(raw))
                if self.on_incomplete:
                    try:
                        self.on_incomplete(raw, peer)
                    except Exception:
                        self.log.exception("[%s] incomplete callback failed", peer)
            with self._lock:
                self._clients.discard(client)
            try:
                client.close()
            except OSError:
                pass

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                client.close()
            except OSError:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._event("stopped")
        return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            client_ips: list[str] = []
            for client in self._clients:
                try:
                    ip = client.getpeername()[0]
                except OSError:
                    continue
                if ip not in client_ips:
                    client_ips.append(ip)
            return {
                "running": self.running,
                "host": self.config.server.host,
                "port": self.port,
                "allowed_client_ips": list(self.config.server.allowed_client_ips),
                "counters": dict(self._counters),
                "last_peer": self._last_peer,
                "last_frame_received_at": (
                    self._last_frame_at.isoformat() if self._last_frame_at else None
                ),
                "client_ips": client_ips,
                "recent_events": list(self._recent),
            }
