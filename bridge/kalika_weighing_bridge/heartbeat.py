"""Periodic health heartbeat from the standalone Bridge to the ERP.

Reliability contract (hard requirements):

  * runs as ONE daemon thread, independent of the TCP receiver, the SQLite
    queue and the transaction forwarder;
  * a heartbeat failure NEVER blocks reception, queueing or forwarding, and
    NEVER marks a transaction failed;
  * HTTP timeout is bounded (``erp.timeout_seconds``) and failures back off
    exponentially up to ``MAX_BACKOFF_SECONDS``;
  * credentials are loaded through the existing provider and are never logged;
  * ``stop()`` shuts the thread down cleanly during Windows Service stop.
"""
from __future__ import annotations

import json
import logging
import random
import ssl
import threading
import urllib.error
import urllib.request
from typing import Any, Callable

from .config import BridgeConfig, get_erp_token

MAX_BACKOFF_SECONDS = 300.0


class HeartbeatSender:
    """Posts the Bridge health payload on a fixed cadence."""

    def __init__(self, config: BridgeConfig, logger: logging.Logger,
                 status_provider: Callable[[], dict[str, Any]]):
        self.config = config
        self.log = logger
        self._status_provider = status_provider
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sent = 0
        self._failed = 0
        self._last_error = ""
        self._last_sent_at: str | None = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def interval(self) -> float:
        return float(self.config.erp.heartbeat_interval_seconds)

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="bridge-heartbeat", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(
                timeout=max(2.0, self.config.erp.timeout_seconds + 1)
            )

    def _loop(self) -> None:
        failures = 0
        while not self._stop.is_set():
            try:
                self.send_once()
                failures = 0
                delay = self.interval
            except Exception as exc:
                failures += 1
                self._failed += 1
                self._last_error = f"{type(exc).__name__}: {exc}"
                self.log.warning(
                    "Heartbeat failed (%s); backing off before retry",
                    self._last_error,
                )
                backoff = min(self.interval * (2 ** (failures - 1)),
                              MAX_BACKOFF_SECONDS)
                delay = backoff + random.uniform(0, min(1.0, self.interval * 0.1))
            self._stop.wait(delay)

    def send_once(self) -> int:
        """Build and post one heartbeat. Returns the HTTP status code."""
        if self.config.queue.dry_run:
            self.log.debug("Heartbeat skipped (dry_run)")
            self._sent += 1
            return 0
        token = get_erp_token(self.config)  # raises ConfigError when missing
        payload = self._status_provider()
        body = json.dumps(payload, default=str).encode("utf-8")
        request = urllib.request.Request(
            self.config.erp.heartbeat_url, data=body, method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
                "X-Bridge-Id": self.config.erp.bridge_id[:80],
            },
        )
        context: ssl.SSLContext | None = None
        if self.config.erp.heartbeat_url.lower().startswith("https://"):
            context = ssl.create_default_context()
            if not self.config.erp.verify_tls:
                context = ssl._create_unverified_context()
        try:
            with urllib.request.urlopen(
                request, timeout=self.config.erp.timeout_seconds, context=context
            ) as response:
                status_code = int(response.status)
                response.read()
        except urllib.error.HTTPError as exc:
            # Drain and close; the body is never logged (it may echo input).
            exc.read()
            status_code = int(exc.code)
        if status_code in (401, 403):
            raise RuntimeError(
                f"ERP rejected heartbeat credential (HTTP {status_code})"
            )
        if not 200 <= status_code < 300:
            raise RuntimeError(f"Heartbeat HTTP {status_code}")
        self._sent += 1
        self._last_error = ""
        self._last_sent_at = payload.get("sent_at")
        # INFO (not DEBUG): the in-place updater tails this line to verify
        # heartbeat delivery after a service restart.
        self.log.info("Heartbeat delivered (HTTP %s)", status_code)
        return status_code

    def stats(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "sent": self._sent,
            "failed": self._failed,
            "last_error": self._last_error,
            "last_sent_at": self._last_sent_at,
            "interval_seconds": self.interval,
        }
