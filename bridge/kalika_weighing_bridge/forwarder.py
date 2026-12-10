"""HTTPS forwarder with durable retry for the standalone Bridge."""
from __future__ import annotations

import json
import logging
import random
import ssl
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any

from .config import BridgeConfig, ConfigError, get_erp_token
from .queue import PENDING, QueueStore


class Forwarder:
    """Posts queued payloads to the authenticated ERP bridge endpoint."""

    def __init__(self, config: BridgeConfig, store: QueueStore,
                 logger: logging.Logger):
        self.config = config
        self.store = store
        self.log = logger
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._token = ""
        self._sent = 0
        self._retried = 0
        self._failed_review = 0
        self._credential_reloads = 0
        self._last_success_at: datetime | None = None

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _load_token(self) -> str:
        if self.config.queue.dry_run:
            return ""
        return get_erp_token(self.config)

    def _ensure_token(self, *, force: bool = False) -> str:
        """Resolve the credential lazily so TCP/queueing never depends on it."""
        if self.config.queue.dry_run:
            return ""
        if force or not self._token:
            token = self._load_token()
            if not token:
                raise ConfigError("ERP bridge credential is empty")
            self._token = token
        return self._token

    def _post(self, payload: dict[str, Any], token: str) -> tuple[int, str]:
        body = json.dumps(payload, default=str).encode("utf-8")
        request = urllib.request.Request(
            self.config.erp.url, data=body, method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
                "X-Bridge-Id": self.config.erp.bridge_id[:80],
            },
        )
        context: ssl.SSLContext | None = None
        if self.config.erp.url.lower().startswith("https://"):
            context = ssl.create_default_context()
            if not self.config.erp.verify_tls:
                context = ssl._create_unverified_context()
        with urllib.request.urlopen(
            request, timeout=self.config.erp.timeout_seconds, context=context
        ) as response:
            return int(response.status), response.read().decode("utf-8", "replace")

    def _post_once(self, payload: dict[str, Any], token: str
                   ) -> tuple[int | None, str, str]:
        """Return (http_status, body, connection_error)."""
        try:
            status, body = self._post(payload, token)
            return status, body, ""
        except urllib.error.HTTPError as exc:
            return int(exc.code), exc.read().decode("utf-8", "replace"), ""
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return None, "", f"ERP connection failed: {exc}"

    @staticmethod
    def _erp_status(body: str) -> str:
        try:
            value = json.loads(body).get("status", "")
            return str(value)
        except (ValueError, AttributeError):
            return ""

    def _backoff(self, attempts: int) -> float:
        base = self.config.queue.retry_base_seconds
        maximum = self.config.queue.retry_max_seconds
        delay = min(base * (2 ** max(0, attempts - 1)), maximum)
        jitter = random.uniform(0, min(base * 0.25, 1.0))
        return round(delay + jitter, 3)

    def process_item(self, item: dict[str, Any]) -> str:
        """Process one claimed queue item and return its resulting status."""
        uid = str(item["uid"])
        if self.config.queue.dry_run:
            self.store.mark_dry_run(uid)
            self.log.info("[%s] DRY_RUN acknowledged (not sent to ERP)", uid)
            self._sent += 1
            return "ACKED_DRY_RUN"

        attempts = int(item.get("attempts") or 0) + 1
        try:
            token = self._ensure_token()
        except Exception as exc:
            return self._retry_or_fail(
                item, attempts, None, "", f"ERP credential unavailable: {exc}"
            )

        try:
            payload = json.loads(item["payload_json"])
        except (TypeError, ValueError) as exc:
            return self._retry_or_fail(
                item, attempts, None, "", f"Queued payload is not valid JSON: {exc}"
            )

        http_status, response, connection_error = self._post_once(payload, token)
        if connection_error:
            return self._retry_or_fail(item, attempts, None, "", connection_error)

        # 401/403 are treated as temporary credential failures. Reload once and
        # retry immediately so a rotated secret restores flow without a restart
        # or manual requeue.
        if http_status in (401, 403):
            try:
                refreshed = self._ensure_token(force=True)
            except Exception as exc:
                refreshed = ""
                self.log.warning("[%s] token reload failed: %s", uid, exc)
            if refreshed and refreshed != token:
                self._credential_reloads += 1
                self.log.warning("[%s] ERP rejected credential; retrying with reloaded token", uid)
                http_status, response, connection_error = self._post_once(
                    payload, refreshed
                )
                if connection_error:
                    return self._retry_or_fail(item, attempts, None, "", connection_error)
            else:
                return self._retry_or_fail(
                    item, attempts, http_status, response,
                    f"ERP rejected bridge credential: HTTP {http_status}",
                )

        erp_status = self._erp_status(response)
        if http_status == 201 and erp_status in {"PROCESSED", "PENDING"}:
            self.store.mark_acked(uid, erp_status=erp_status or "PROCESSED",
                                  http_status=http_status, response=response)
            self.log.info("[%s] ERP accepted: %s", uid, erp_status or "PROCESSED")
            self._sent += 1
            self._last_success_at = datetime.now(timezone.utc)
            return "ACKED"
        if http_status == 200 and erp_status == "DUPLICATE":
            self.store.mark_duplicate(uid, erp_status=erp_status,
                                      http_status=http_status, response=response)
            self.log.info("[%s] ERP duplicate (already recorded)", uid)
            self._sent += 1
            self._last_success_at = datetime.now(timezone.utc)
            return "ACKED_DUPLICATE"
        if erp_status == "FAILED" or http_status in (400, 404, 422):
            error = f"ERP rejected transaction: HTTP {http_status} {erp_status}"
            self.store.mark_failed_review(uid, erp_status=erp_status,
                                          http_status=http_status,
                                          response=response, error=error)
            self.log.error("[%s] %s | %s", uid, error, response[:500])
            self._failed_review += 1
            return "FAILED_REVIEW"
        if http_status == 429 or (http_status is not None and http_status >= 500):
            return self._retry_or_fail(
                item, attempts, http_status, response,
                f"ERP temporarily unavailable: HTTP {http_status}",
            )
        return self._retry_or_fail(
            item, attempts, http_status, response,
            f"Unexpected ERP response: HTTP {http_status}",
        )

    def _retry_or_fail(self, item: dict[str, Any], attempts: int,
                       http_status: int | None, response: str,
                       error: str) -> str:
        uid = str(item["uid"])
        maximum = self.config.queue.max_attempts
        if maximum and attempts >= maximum:
            self.store.mark_failed_review(
                uid, erp_status="", http_status=http_status,
                response=response, error=f"{error} (max attempts reached)",
            )
            self.log.error("[%s] giving up after %s attempts: %s", uid, attempts, error)
            self._failed_review += 1
            return "FAILED_REVIEW"
        delay = self._backoff(attempts)
        self.store.mark_retry(uid, attempts=attempts, delay=delay,
                              http_status=http_status, response=response, error=error)
        self.log.warning("[%s] retry %s in %.1fs: %s", uid, attempts, delay, error)
        self._retried += 1
        return PENDING

    def run_once(self) -> bool:
        """Claim and process at most one due item. Returns True if one was processed."""
        item = self.store.claim_next()
        if item is None:
            return False
        try:
            self.process_item(item)
        except Exception as exc:
            attempts = int(item.get("attempts") or 0) + 1
            self._retry_or_fail(item, attempts, None, "",
                                f"Unexpected forwarder error: {exc}")
            self.log.exception("[%s] unexpected forwarder error", item["uid"])
        return True

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        # Deliberately do not load the token here. Local reception and durable
        # queueing must work even if ERP credentials are absent or expired.
        self._thread = threading.Thread(target=self._loop, name="bridge-forwarder",
                                        daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                worked = self.run_once()
            except Exception:
                self.log.exception("Forwarder loop error")
                worked = False
            if not worked:
                self._stop.wait(self.config.queue.poll_seconds)

    def stop(self) -> None:
        self._stop.set()
        joined = True
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=max(2.0, self.config.erp.timeout_seconds + 1))
            joined = not self._thread.is_alive()
        if joined:
            self.store.reset_in_flight()
        else:
            self.log.warning(
                "Forwarder thread still active during stop; in-flight rows will be "
                "recovered on next start"
            )

    def stats(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "sent": self._sent,
            "retries": self._retried,
            "failed_review": self._failed_review,
            "credential_reloads": self._credential_reloads,
            "last_successful_sync_at": (
                self._last_success_at.isoformat() if self._last_success_at else None
            ),
        }
