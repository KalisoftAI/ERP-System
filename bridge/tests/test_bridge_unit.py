"""Bridge unit tests. Plain asserts; no pytest dependency.

Run from the repository root:

    python bridge/tests/test_bridge_unit.py
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
from dataclasses import asdict
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BRIDGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BRIDGE_ROOT.parent
sys.path.insert(0, str(BRIDGE_ROOT))
sys.path.insert(0, str(REPO_ROOT / "backend"))

from fixtures import fixture_b_variant, load_erp_fixtures  # noqa: E402

from kalika_weighing_bridge import __version__  # noqa: E402
from kalika_weighing_bridge.bridge import WeighingBridge  # noqa: E402
from kalika_weighing_bridge.cli import main as cli_main  # noqa: E402
from kalika_weighing_bridge.config import (  # noqa: E402
    BridgeConfig, ConfigError, ErpConfig, LoggingConfig, QueueConfig,
    ServerConfig, get_erp_token, load_config,
)
from kalika_weighing_bridge.forwarder import Forwarder  # noqa: E402
from kalika_weighing_bridge.parser import (  # noqa: E402
    TspFrameBuffer, make_transaction_id, parse_frame,
)
from kalika_weighing_bridge.queue import (  # noqa: E402
    ACKED, ACKED_DUPLICATE, FAILED_REVIEW, IN_FLIGHT, PENDING,
    PARSE_FAILED_REVIEW, QueueStore,
)
from kalika_weighing_bridge.tcp_server import TcpReceiver  # noqa: E402
from kalika_weighing_bridge import windows_service as winsvc  # noqa: E402
from app.services.tspl_parser import parse_frame as erp_parse_frame  # noqa: E402


def _wait(predicate, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _config(tmp: str, *, erp_url: str = "http://127.0.0.1:1",
            poll: float = 0.05):
    root = Path(tmp)
    return BridgeConfig(
        server=ServerConfig(host="127.0.0.1", port=0,
                            allowed_client_ips=("127.0.0.1",)),
        erp=ErpConfig(base_url=erp_url, token_provider="text", token="unit-token",
                      timeout_seconds=3),
        queue=QueueConfig(db_path=root / "queue.sqlite3", retry_base_seconds=0.05,
                          retry_max_seconds=0.2, poll_seconds=poll, dry_run=False),
        logging=LoggingConfig(level="ERROR", directory=root / "logs"),
    )


def test_parser_parity_with_erp():
    fixtures = load_erp_fixtures()
    for raw in (b"".join(fixtures.FIXTURE_A_CHUNKS), fixtures.SYNTHETIC_FIXTURE_B):
        bridge_slip = parse_frame(raw)
        erp_slip = erp_parse_frame(raw)
        assert asdict(bridge_slip) == asdict(erp_slip)
        bridge_payload = bridge_slip.to_payload(transaction_id="parity-check")
        erp_payload = erp_slip.to_payload(transaction_id="parity-check")
        assert bridge_payload == erp_payload
    assert parse_frame(fixture_b_variant(suffix="M")).to_payload(
        transaction_id="m")["core_size_mm"] == 8


def _write_config(tmp: str, text: str) -> Path:
    path = Path(tmp) / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_windows_service_static_and_registration():
    """Static checks only; real Windows Service install is NOT verified here."""
    source = (BRIDGE_ROOT / "kalika_weighing_bridge" /
              "windows_service.py").read_text(encoding="utf-8")
    assert "serviceconfig" not in source
    assert "win32service.SERVICE_AUTO_START" in source
    assert "SERVICE_CLASS_STRING" in source
    assert "winErr=" not in source and "error=" not in source
    assert "waitHint=" in source and "win32ExitCode=" in source

    class FakeWin32Service:
        SERVICE_AUTO_START = 2

    class FakeUtil:
        calls: list[tuple[str, tuple, dict]] = []

        @classmethod
        def InstallService(cls, *args, **kwargs):
            cls.calls.append(("install", args, kwargs))

        @classmethod
        def ChangeServiceConfig(cls, *args, **kwargs):
            cls.calls.append(("update", args, kwargs))

    saved = (winsvc.win32serviceutil, winsvc.win32service,
             winsvc.SERVICE_CLASS, winsvc.SERVICE_CLASS_STRING)
    try:
        winsvc.win32serviceutil = FakeUtil
        winsvc.win32service = FakeWin32Service
        winsvc.SERVICE_CLASS = object()
        winsvc.SERVICE_CLASS_STRING = "unit.fake.WeighingBridgeService"
        assert winsvc.service_available() is True

        winsvc.install_service()
        winsvc.update_service()
        assert [call[0] for call in FakeUtil.calls] == ["install", "update"]
        for _name, args, kwargs in FakeUtil.calls:
            assert args[0] == "unit.fake.WeighingBridgeService"
            assert args[1] == winsvc.SERVICE_NAME
            assert kwargs["startType"] == FakeWin32Service.SERVICE_AUTO_START
            assert kwargs["description"] == winsvc.DESCRIPTION
    finally:
        (winsvc.win32serviceutil, winsvc.win32service,
         winsvc.SERVICE_CLASS, winsvc.SERVICE_CLASS_STRING) = saved


def test_windows_script_static_checks():
    install_script = (BRIDGE_ROOT / "install-windows-service.ps1").read_text(
        encoding="utf-8")
    update_script = (BRIDGE_ROOT / "update-windows-service.ps1").read_text(
        encoding="utf-8")

    for script in (install_script, update_script):
        assert "Assert-Administrator" in script
        assert "$LASTEXITCODE" in script
        assert "Wait-ServiceStatus" in script
        assert "icacls" in script

    assert "SecureString" in install_script
    assert "BridgeToken" in install_script
    assert "failure" in install_script

    assert "BackupData" in update_script
    assert "WAL/SHM" in update_script
    assert "throw $originalError" in update_script
    assert "Rollback also failed" in update_script


def test_deployment_script_secret_wiring():
    deploy = (REPO_ROOT / "deploy.sh").read_text(encoding="utf-8")
    assert "WEIGHING_BRIDGE_TOKEN_SHA256=$BRIDGE_DIGEST_SECRET:latest" in deploy
    assert "WEIGHING_BRIDGE_TOKEN=$BRIDGE_TOKEN_SECRET:latest" in deploy
    assert "--set-secrets=\"$SECRET_ARGS\"" in deploy
    assert "JWT_SECRET=${JWT_SECRET}," not in deploy
    assert "must contain exactly 64 hex characters" in deploy


def test_config_hardening():
    valid = '''
environment = "production"
[server]
host = "127.0.0.1"
port = 8234
allowed_client_ips = ["127.0.0.1"]
[erp]
base_url = "https://erp.example.test"
api_path = "/production/machine/bridge/transactions"
token_provider = "env"
token_env = "KALIKA_BRIDGE_UNIT_ENV"
bridge_id = "office-pc-bs44"
verify_tls = true
[queue]
db_path = "queue.sqlite3"
dry_run = false
[logging]
level = "ERROR"
directory = "logs"
'''
    with tempfile.TemporaryDirectory() as tmp:
        config = load_config(_write_config(tmp, valid))
        assert config.environment == "production"
        assert config.erp.verify_tls is True
        assert config.queue.dry_run is False

        invalid_variants = [
            valid.replace("https://erp.example.test", "http://erp.example.test"),
            valid.replace("verify_tls = true", "verify_tls = false"),
            valid.replace('token_provider = "env"',
                          'token_provider = "text"\ntoken = "literal-secret"'),
            valid.replace("dry_run = false", 'dry_run = "false"'),
            valid.replace('bridge_id = "office-pc-bs44"',
                          f'bridge_id = "{"x" * 81}"'),
        ]
        for variant in invalid_variants:
            try:
                load_config(_write_config(tmp, variant))
            except ConfigError:
                continue
            raise AssertionError("invalid config was accepted")

        production_text = BridgeConfig(
            erp=ErpConfig(token_provider="text", token="literal"),
            environment="production",
        )
        try:
            get_erp_token(production_text)
        except ConfigError:
            pass
        else:
            raise AssertionError("text token provider accepted in production")


def test_queue_duplicate_recovery_and_parse_failure():
    with tempfile.TemporaryDirectory() as tmp:
        store = QueueStore(_config(tmp).queue.db_path)
        raw = fixture_b_variant(box="11")
        uid = make_transaction_id("unit", raw)
        payload = parse_frame(raw).to_payload(transaction_id=uid)
        assert store.enqueue(uid=uid, raw_frame=raw, payload=payload,
                             parser_version=__version__, machine_id="unit",
                             source_ip="127.0.0.1") == "inserted"
        assert store.enqueue(uid=uid, raw_frame=raw, payload=payload,
                             parser_version=__version__, machine_id="unit",
                             source_ip="127.0.0.1") == "duplicate"
        assert store.get(uid)["duplicate_count"] == 1
        assert store.stats()["total"] == 1

        claimed = store.claim_next()
        assert claimed is not None and claimed["uid"] == uid
        assert store.get(uid)["status"] == IN_FLIGHT
        assert store.reset_in_flight() == 1
        assert store.get(uid)["status"] == PENDING

        bad_uid = make_transaction_id("unit", raw + b"-bad")
        assert store.enqueue(uid=bad_uid, raw_frame=raw + b"-bad", payload=None,
                             parser_version=__version__, machine_id="unit",
                             source_ip="127.0.0.1",
                             parse_error="IncompleteFrameError: test") == "inserted"
        assert store.get(bad_uid)["status"] == PARSE_FAILED_REVIEW
        assert store.claim_next()["uid"] == uid  # review items are never auto-sent


def test_queue_durability_retention_and_parse_failed_requeue():
    with tempfile.TemporaryDirectory() as tmp:
        store = QueueStore(_config(tmp).queue.db_path)
        with store._session() as conn:
            assert int(conn.execute("PRAGMA synchronous").fetchone()[0]) == 2

        raw = fixture_b_variant(box="51")
        bad_uid = make_transaction_id("unit", raw + b"-bad")
        assert store.enqueue(uid=bad_uid, raw_frame=raw + b"-bad", payload=None,
                             parser_version=__version__, machine_id="unit",
                             source_ip="127.0.0.1",
                             parse_error="test failure") == "inserted"
        assert store.requeue(bad_uid) is False
        assert store.get(bad_uid)["status"] == PARSE_FAILED_REVIEW

        payload = parse_frame(raw).to_payload(transaction_id=bad_uid)
        assert store.requeue(bad_uid, payload=payload,
                             parser_version=__version__) is True
        assert store.get(bad_uid)["status"] == PENDING
        assert json.loads(store.get(bad_uid)["payload_json"]) == json.loads(
            json.dumps(payload, default=str)
        )

        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        old = "2000-01-01T00:00:00.000+00:00"
        for i in range(3):
            uid = f"acked-{i}"
            store.enqueue(uid=uid, raw_frame=raw, payload=payload,
                          parser_version=__version__, machine_id="unit",
                          source_ip="127.0.0.1")
            store.mark_acked(uid, erp_status="PROCESSED", http_status=201,
                             response="{}")
        with store._session() as conn:
            conn.execute("UPDATE transactions SET acked_at = ? WHERE uid LIKE 'acked-%'",
                         (old,))
        # Age cleanup removes all three; review rows such as bad_uid are never
        # automatically deleted.
        purged = store.purge_terminal(retention_days=1, retention_max_rows=0)
        assert purged["deleted_by_age"] == 3 and purged["remaining"] == 1
        assert store.get(bad_uid) is not None


def test_abrupt_process_exit_in_flight_recovery():
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "crash.sqlite3"
        code = f'''
import os, sys
sys.path.insert(0, {str(BRIDGE_ROOT)!r})
from kalika_weighing_bridge.queue import QueueStore
store = QueueStore({str(db_path)!r})
store.enqueue(uid="killed", raw_frame=b"raw", payload={{"box_number": "9"}},
              parser_version="test", machine_id="unit", source_ip="127.0.0.1")
claim = store.claim_next()
assert claim and claim["uid"] == "killed"
os._exit(0)
'''
        subprocess.run([sys.executable, "-c", code], check=True,
                       capture_output=True, text=True)
        store = QueueStore(db_path)
        assert store.get("killed")["status"] == IN_FLIGHT
        assert store.reset_in_flight() == 1
        assert store.get("killed")["status"] == PENDING


def test_max_attempts_honoured_for_unexpected_exception():
    with tempfile.TemporaryDirectory() as tmp:
        base = _config(tmp)
        config = BridgeConfig(
            server=base.server, erp=base.erp,
            queue=QueueConfig(**{**base.queue.__dict__, "max_attempts": 2}),
            logging=base.logging,
        )
        store = QueueStore(config.queue.db_path)
        uid = "bad-payload"
        store.enqueue(uid=uid, raw_frame=b"raw", payload={"box_number": "1"},
                      parser_version=__version__, machine_id="unit",
                      source_ip="127.0.0.1")
        with store._session() as conn:
            conn.execute("UPDATE transactions SET payload_json = 'not-json' WHERE uid = ?",
                         (uid,))
        forwarder = Forwarder(config, store, _silent_logger())
        store.claim_next()
        assert forwarder.process_item(store.get(uid)) == PENDING
        store.claim_next()
        assert forwarder.process_item(store.get(uid)) == FAILED_REVIEW


def test_complete_frames_survive_oversized_incomplete_tail():
    marker = b"<xpml><end/></xpml>"
    frame1 = b"A" + marker
    frame2 = b"B" + marker
    tail = b"X" * 64

    buffer = TspFrameBuffer(max_bytes=8)
    result = buffer.feed_detailed(frame1 + frame2 + tail)
    assert result.frames == [frame1, frame2]
    assert result.oversized_incomplete == tail
    assert buffer.flush() == []

    with tempfile.TemporaryDirectory() as tmp:
        config = _config(tmp)
        config = BridgeConfig(
            server=ServerConfig(host="127.0.0.1", port=0,
                                allowed_client_ips=("127.0.0.1",),
                                max_frame_bytes=8),
            erp=config.erp, queue=config.queue, logging=config.logging,
        )
        frames: list[bytes] = []
        incomplete: list[bytes] = []
        receiver = TcpReceiver(
            config, _silent_logger(), lambda frame, peer: frames.append(frame),
            on_incomplete=lambda raw, peer: incomplete.append(raw),
        )
        try:
            started = receiver.start()
            with socket.create_connection(("127.0.0.1", started["port"]), timeout=3) as sock:
                sock.sendall(frame1 + frame2 + tail)
            assert _wait(lambda: len(frames) == 2)
            assert frames == [frame1, frame2]
            assert _wait(lambda: len(incomplete) == 1)
            assert incomplete == [tail]
            counters = receiver.status()["counters"]
            assert counters["frames_received"] == 2
            assert counters["oversized_incomplete_dropped"] == 1
            assert counters["oversized_incomplete_bytes"] == len(tail)
            assert counters["incomplete_dropped"] == 0
        finally:
            receiver.stop()


def test_tcp_fragmentation_one_byte_incomplete_and_allowlist():
    fixtures = load_erp_fixtures()
    raw_a = b"".join(fixtures.FIXTURE_A_CHUNKS)
    with tempfile.TemporaryDirectory() as tmp:
        config = _config(tmp)
        frames: list[bytes] = []
        receiver = TcpReceiver(config, _silent_logger(), lambda frame, peer: frames.append(frame))
        try:
            started = receiver.start()
            assert started["running"] and started["port"] > 0
            assert not receiver._is_allowed("192.168.0.99")
            assert receiver._is_allowed("127.0.0.1")

            with socket.create_connection(("127.0.0.1", started["port"]), timeout=3) as sock:
                for chunk in fixtures.FIXTURE_A_CHUNKS:      # 400 + 400 + 303
                    sock.sendall(chunk)
                assert _wait(lambda: len(frames) == 1), "400/400/303 split must form one frame"
                for byte in raw_a:
                    sock.sendall(bytes([byte]))
                assert _wait(lambda: len(frames) == 2), "one-byte chunks must form one frame"
                sock.sendall(raw_a[:200])                    # incomplete tail
            assert _wait(lambda: receiver.status()["counters"]["incomplete_dropped"] == 1)
            assert receiver.status()["counters"]["frames_received"] == 2
        finally:
            receiver.stop()


class _RotatingTokenHandler(BaseHTTPRequestHandler):
    valid_tokens: set[str] = set()
    received: list[str] = []
    bodies: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        try:
            _RotatingTokenHandler.bodies.append(json.loads(body.decode("utf-8")))
        except (ValueError, UnicodeDecodeError):
            pass
        auth = self.headers.get("Authorization", "")
        _RotatingTokenHandler.received.append(auth)
        if auth == f"Bearer {next(iter(_RotatingTokenHandler.valid_tokens or {''}))}":
            token = auth[7:]
        else:
            token = ""
        if token and token in _RotatingTokenHandler.valid_tokens:
            status_code, body = 201, {"status": "PROCESSED"}
        else:
            status_code, body = 401, {"status": "UNAUTHORIZED"}
        payload = json.dumps(body).encode()
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        pass


def test_missing_token_does_not_prevent_local_reception():
    env_name = "KALIKA_BRIDGE_UNIT_MISSING_TOKEN"
    os.environ.pop(env_name, None)
    with tempfile.TemporaryDirectory() as tmp:
        base = _config(tmp, poll=0.5)
        config = BridgeConfig(
            server=base.server,
            erp=ErpConfig(**{**base.erp.__dict__,
                             "token_provider": "env", "token_env": env_name,
                             "token": ""}),
            queue=base.queue, logging=base.logging,
        )
        bridge = WeighingBridge(config, _silent_logger())
        try:
            status = bridge.start()
            assert status["tcp"]["running"]
            raw = fixture_b_variant(box="41")
            uid = make_transaction_id(config.erp.bridge_id, raw)
            bridge.handle_frame(raw, "127.0.0.1:12345")
            row = bridge.store.get(uid)
            assert row is not None and row["status"] == PENDING
            assert row["raw_frame"] == raw
        finally:
            bridge.stop()
    os.environ.pop(env_name, None)


def test_token_rotation_recovers_queued_transaction():
    env_name = "KALIKA_BRIDGE_UNIT_ROTATING_TOKEN"
    old_value = os.environ.get(env_name)
    try:
        os.environ[env_name] = "expired-token"
        _RotatingTokenHandler.valid_tokens = {"replacement-token"}
        _RotatingTokenHandler.received = []
        _RotatingTokenHandler.bodies = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), _RotatingTokenHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                base = _config(tmp)
                config = BridgeConfig(
                    server=base.server,
                    erp=ErpConfig(**{**base.erp.__dict__,
                                     "base_url": f"http://127.0.0.1:{server.server_port}",
                                     "token_provider": "env", "token_env": env_name,
                                     "token": ""}),
                    queue=base.queue, logging=base.logging,
                )
                store = QueueStore(config.queue.db_path)
                forwarder = Forwarder(config, store, _silent_logger())
                raw = fixture_b_variant(box="42")
                uid = make_transaction_id("unit", raw)
                payload = parse_frame(raw).to_payload(transaction_id=uid)
                payload["weighed_at"] = "2026-11-23T08:35:33+00:00"
                payload["weighed_at_source"] = "BRIDGE_RECEIVED"
                store.enqueue(uid=uid, raw_frame=raw, payload=payload,
                              parser_version=__version__, machine_id="unit",
                              source_ip="127.0.0.1")

                # Expired credential: retry, do not send to review or lose the job.
                store.claim_next()
                assert forwarder.process_item(store.get(uid)) == PENDING
                assert store.get(uid)["status"] == PENDING
                assert store.get(uid)["attempts"] == 1

                # New credential in the provider: same forwarder reloads and sends.
                os.environ[env_name] = "replacement-token"
                store.claim_next()
                assert forwarder.process_item(store.get(uid)) == ACKED
                assert _RotatingTokenHandler.received == [
                    "Bearer expired-token", "Bearer expired-token",
                    "Bearer replacement-token",
                ]
                # Token failure/reload retries resend the SAME weighing instant.
                assert len(_RotatingTokenHandler.bodies) == 3
                assert {b.get("weighed_at") for b in _RotatingTokenHandler.bodies} == {
                    "2026-11-23T08:35:33+00:00"
                }
                assert {b.get("weighed_at_source") for b in _RotatingTokenHandler.bodies} == {
                    "BRIDGE_RECEIVED"
                }
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
    finally:
        if old_value is None:
            os.environ.pop(env_name, None)
        else:
            os.environ[env_name] = old_value


class _ScriptedHandler(BaseHTTPRequestHandler):
    responses: list[tuple[int, dict]] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        assert self.headers.get("Authorization") == "Bearer unit-token"
        assert self.headers.get("X-Bridge-Id")
        status_code, body = _ScriptedHandler.responses.pop(0)
        payload = json.dumps(body).encode()
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        pass


def test_forwarder_ack_duplicate_retry_and_failed_review():
    with tempfile.TemporaryDirectory() as tmp:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _ScriptedHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            config = _config(tmp, erp_url=f"http://127.0.0.1:{server.server_port}")
            store = QueueStore(config.queue.db_path)
            forwarder = Forwarder(config, store, _silent_logger())
            raw = fixture_b_variant(box="21")
            uid = make_transaction_id("unit", raw)
            payload = parse_frame(raw).to_payload(transaction_id=uid)
            store.enqueue(uid=uid, raw_frame=raw, payload=payload,
                          parser_version=__version__, machine_id="unit",
                          source_ip="127.0.0.1")

            _ScriptedHandler.responses = [(201, {"status": "PROCESSED"})]
            store.claim_next()
            assert forwarder.process_item(store.get(uid)) == ACKED

            _ScriptedHandler.responses = [(200, {"status": "DUPLICATE"})]
            store.requeue(uid)
            store.claim_next()
            assert forwarder.process_item(store.get(uid)) == ACKED_DUPLICATE

            _ScriptedHandler.responses = [(503, {"status": "DOWN"})]
            store.requeue(uid)
            store.claim_next()
            assert forwarder.process_item(store.get(uid)) == PENDING
            row = store.get(uid)
            assert row["attempts"] == 1 and row["next_attempt_at"] > row["last_attempt_at"]

            _ScriptedHandler.responses = [(201, {"status": "PROCESSED"})]
            store.claim_next()
            assert forwarder.process_item(store.get(uid)) == ACKED

            _ScriptedHandler.responses = [(200, {"status": "FAILED", "error": "negative"})]
            store.requeue(uid)
            store.claim_next()
            assert forwarder.process_item(store.get(uid)) == FAILED_REVIEW
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


def test_bridge_persists_frame_before_forwarding():
    with tempfile.TemporaryDirectory() as tmp:
        config = _config(tmp, erp_url="http://127.0.0.1:1", poll=0.5)
        bridge = WeighingBridge(config, _silent_logger())
        raw = fixture_b_variant(box="31")
        uid = make_transaction_id(config.erp.bridge_id, raw)
        bridge.handle_frame(raw, "127.0.0.1:12345")
        row = bridge.store.get(uid)
        assert row is not None and row["status"] == PENDING
        assert row["raw_frame"] == raw
        assert json.loads(row["payload_json"])["box_number"] == "31"
        bridge.handle_frame(raw, "127.0.0.1:12345")
        assert bridge.store.get(uid)["duplicate_count"] == 1


def test_tcp_first_received_timestamp_survives_fragmentation():
    raw = b"".join(load_erp_fixtures().FIXTURE_A_CHUNKS)
    frames: list[bytes] = []
    timestamps: list[datetime] = []

    def on_frame(frame, peer, received_at):
        frames.append(frame)
        timestamps.append(received_at)

    with tempfile.TemporaryDirectory() as tmp:
        receiver = TcpReceiver(_config(tmp), _silent_logger(), on_frame)
        try:
            started = receiver.start()
            with socket.create_connection(("127.0.0.1", started["port"]), timeout=3) as sock:
                sock.sendall(raw[:400])
                time.sleep(0.05)
                after_first_chunk = datetime.now(timezone.utc)
                sock.sendall(raw[400:])
                assert _wait(lambda: len(frames) == 1)
            assert len(timestamps) == 1
            assert timestamps[0].tzinfo is not None
            assert timestamps[0] <= after_first_chunk, (
                "timestamp must come from the FIRST chunk, not frame completion"
            )
        finally:
            receiver.stop()


def test_bridge_weighing_timestamp_fallback_and_immutability():
    with tempfile.TemporaryDirectory() as tmp:
        config = _config(tmp)
        bridge = WeighingBridge(config, _silent_logger())
        first_received = datetime(2026, 11, 30, 4, 5, 6, tzinfo=timezone.utc)

        raw = fixture_b_variant(box="51")
        uid = make_transaction_id(config.erp.bridge_id, raw)
        bridge.handle_frame(raw, "127.0.0.1:12345", first_received)
        payload = json.loads(bridge.store.get(uid)["payload_json"])
        assert payload["weighed_at"] == first_received.isoformat()
        assert payload["weighed_at_source"] == "BRIDGE_RECEIVED"

        # Recovery/requeue only changes queue state — the payload is untouched.
        bridge.store.claim_next()
        bridge.store.reset_in_flight()
        assert bridge.store.requeue(uid) is True
        recovered = json.loads(bridge.store.get(uid)["payload_json"])
        assert recovered["weighed_at"] == first_received.isoformat()
        assert recovered["weighed_at_source"] == "BRIDGE_RECEIVED"

        # A machine-generated timestamp always wins over the TCP fallback.
        stamped = load_erp_fixtures().fixture_with_time_value("14:05:33")
        stamped_uid = make_transaction_id(config.erp.bridge_id, stamped)
        bridge.handle_frame(stamped, "127.0.0.1:12345", first_received)
        stamped_payload = json.loads(bridge.store.get(stamped_uid)["payload_json"])
        assert stamped_payload["weighed_at"] == "2026-11-23T08:35:33+00:00"
        assert stamped_payload["weighed_at_source"] == "MACHINE_TSPL"


def test_cli_reparse_requeue_keeps_original_receive_time():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db_path = (root / "cli-queue.sqlite3").as_posix()
        logs_dir = (root / "logs").as_posix()
        config_path = _write_config(tmp, f'''
environment = "production"
[server]
host = "127.0.0.1"
port = 8234
allowed_client_ips = ["127.0.0.1"]
[erp]
base_url = "https://erp.example.test"
api_path = "/production/machine/bridge/transactions"
token_provider = "env"
token_env = "KALIKA_BRIDGE_UNIT_ENV"
bridge_id = "office-pc-bs44"
verify_tls = true
[queue]
db_path = "{db_path}"
dry_run = false
[logging]
level = "ERROR"
directory = "{logs_dir}"
''')
        store = QueueStore(db_path)
        uid = "cli-reparse"
        raw = fixture_b_variant(box="77")
        assert store.enqueue(
            uid=uid, raw_frame=raw, payload=None, parser_version="old",
            machine_id="unit", source_ip="127.0.0.1",
        ) == "inserted"
        received_at = store.get(uid)["received_at"]

        assert cli_main(["--config", str(config_path), "requeue", uid]) == 0
        row = store.get(uid)
        assert row["status"] == PENDING
        payload = json.loads(row["payload_json"])
        assert payload["weighed_at"] == received_at
        assert payload["weighed_at_source"] == "BRIDGE_RECEIVED"


def _silent_logger():
    import logging
    logger = logging.getLogger("unit-test")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    return logger


if __name__ == "__main__":
    test_parser_parity_with_erp()
    test_config_hardening()
    test_windows_service_static_and_registration()
    test_windows_script_static_checks()
    test_deployment_script_secret_wiring()
    test_queue_duplicate_recovery_and_parse_failure()
    test_queue_durability_retention_and_parse_failed_requeue()
    test_abrupt_process_exit_in_flight_recovery()
    test_max_attempts_honoured_for_unexpected_exception()
    test_complete_frames_survive_oversized_incomplete_tail()
    test_tcp_fragmentation_one_byte_incomplete_and_allowlist()
    test_missing_token_does_not_prevent_local_reception()
    test_token_rotation_recovers_queued_transaction()
    test_forwarder_ack_duplicate_retry_and_failed_review()
    test_bridge_persists_frame_before_forwarding()
    test_tcp_first_received_timestamp_survives_fragmentation()
    test_bridge_weighing_timestamp_fallback_and_immutability()
    test_cli_reparse_requeue_keeps_original_receive_time()
    print("Bridge unit tests passed.")
