"""Bridge heartbeat tests. Plain asserts; no pytest dependency.

Run from the repository root:

    python bridge/tests/test_heartbeat.py
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BRIDGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BRIDGE_ROOT.parent
sys.path.insert(0, str(BRIDGE_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from kalika_weighing_bridge.bridge import WeighingBridge
from kalika_weighing_bridge.config import (
    BridgeConfig, ErpConfig, LoggingConfig, QueueConfig, ServerConfig,
)
from kalika_weighing_bridge.heartbeat import HeartbeatSender
from kalika_weighing_bridge.tcp_server import TcpReceiver


def _config(erp_url, *, interval=0.1, timeout=2.0):
    root = Path(tempfile.mkdtemp()) if False else None
    import tempfile
    root = Path(tempfile.mkdtemp())
    return BridgeConfig(
        server=ServerConfig(host="127.0.0.1", port=0,
                            allowed_client_ips=("127.0.0.1",)),
        erp=ErpConfig(base_url=erp_url, token_provider="text", token="unit-token",
                      timeout_seconds=timeout, heartbeat_interval_seconds=interval),
        queue=QueueConfig(db_path=root / "queue.sqlite3", retry_base_seconds=0.05,
                          retry_max_seconds=0.2, poll_seconds=0.05, dry_run=False),
        logging=LoggingConfig(level="ERROR", directory=root / "logs"),
    )


def _wait(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    status_code = 200
    captured: list[dict] = []
    event: threading.Event | None = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = None
        type(self).captured.append(payload)
        if type(self).event is not None:
            type(self).event.set()
        self.send_response(type(self).status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_request(self, *args, **kwargs):
        pass


def _server(status_code=200):
    _Handler.status_code = status_code
    _Handler.captured = []
    _Handler.event = threading.Event()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{srv.server_port}"
    return srv, thread, url


def test_heartbeat_success():
    srv, thread, url = _server(200)
    try:
        cfg = _config(url, interval=0.1)
        bridge = WeighingBridge(cfg)
        bridge.start()
        # Wait for at least one successful heartbeat.
        assert _wait(lambda: bridge.heartbeat.stats()["sent"] >= 1, timeout=5.0), \
            "heartbeat never sent"
        bridge.stop()
        assert bridge.heartbeat.stats()["sent"] >= 1
        assert bridge.heartbeat.stats()["failed"] == 0
        assert _Handler.captured, "server never received a heartbeat"
        payload = _Handler.captured[0]
        assert payload is not None
        assert payload["service_running"] is True
        assert payload["bridge_version"] == "1.0.0"
        assert "queue" in payload and payload["queue"]["total"] == 0
        assert "tcp_listener_running" in payload
        assert "connected_client_ips" in payload
        assert payload["last_frame_received_at"] is None
    finally:
        srv.shutdown()
        thread.join(timeout=2)


def test_heartbeat_auth_failure():
    srv, thread, url = _server(401)
    try:
        cfg = _config(url, interval=0.1)
        sender = HeartbeatSender(cfg, __import__("logging").getLogger("hb"),
                                 lambda: {"service_running": True,
                                          "queue": {"pending": 0, "in_flight": 0,
                                                    "failed": 0, "review": 0,
                                                    "total": 0}})
        sender.start()
        assert _wait(lambda: sender.stats()["failed"] >= 1, timeout=5.0), \
            "heartbeat failure not recorded"
        sender.stop()
        assert sender.stats()["sent"] == 0
        assert sender.stats()["failed"] >= 1
    finally:
        srv.shutdown()
        thread.join(timeout=2)


def test_heartbeat_network_timeout():
    # Closed port → connection refused immediately; counts as failure.
    cfg = _config("http://127.0.0.1:1", interval=0.1, timeout=1.0)
    sender = HeartbeatSender(cfg, __import__("logging").getLogger("hb"),
                             lambda: {"service_running": True,
                                      "queue": {"pending": 0, "in_flight": 0,
                                                "failed": 0, "review": 0,
                                                "total": 0}})
    sender.start()
    assert _wait(lambda: sender.stats()["failed"] >= 1, timeout=5.0), \
        "network failure not recorded"
    sender.stop()
    assert sender.stats()["sent"] == 0
    assert sender.stats()["failed"] >= 1


def test_heartbeat_failure_does_not_stop_tcp():
    srv, thread, url = _server(500)
    try:
        cfg = _config(url, interval=0.1)
        bridge = WeighingBridge(cfg)
        bridge.start()
        # TCP receiver must remain running even though heartbeats fail.
        assert bridge.tcp.running is True
        time.sleep(0.4)
        assert bridge.tcp.running is True
        bridge.stop()
    finally:
        srv.shutdown()
        thread.join(timeout=2)


def test_heartbeat_clean_shutdown():
    srv, thread, url = _server(200)
    try:
        cfg = _config(url, interval=0.1)
        sender = HeartbeatSender(cfg, __import__("logging").getLogger("hb"),
                                 lambda: {"service_running": True,
                                          "queue": {"pending": 0, "in_flight": 0,
                                                    "failed": 0, "review": 0,
                                                    "total": 0}})
        sender.start()
        assert sender.running is True
        sender.stop()
        assert sender.running is False
    finally:
        srv.shutdown()
        thread.join(timeout=2)


if __name__ == "__main__":
    test_heartbeat_success()
    test_heartbeat_auth_failure()
    test_heartbeat_network_timeout()
    test_heartbeat_failure_does_not_stop_tcp()
    test_heartbeat_clean_shutdown()
    print("Bridge heartbeat tests passed.")
