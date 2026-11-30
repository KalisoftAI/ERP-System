"""Windows Service wrapper for the Kalika Weighing Bridge.

Requires pywin32. The service reads its TOML config path from the system
environment variable KALIKA_BRIDGE_CONFIG (set by install-windows-service.ps1).

This module is deliberately import-safe on non-Windows systems so that unit
tests can inspect it without pywin32. No real service installation is attempted
by the test suite.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path

try:  # imported only on Windows with pywin32 installed
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil
except ImportError:  # pragma: no cover - non-Windows development
    servicemanager = None  # type: ignore[assignment]
    win32event = None  # type: ignore[assignment]
    win32service = None  # type: ignore[assignment]
    win32serviceutil = None  # type: ignore[assignment]

from .bridge import WeighingBridge
from .config import BridgeConfig, ConfigError, load_config

SERVICE_NAME = "KalikaWeighingBridge"
DISPLAY_NAME = "Kalika Weighing Machine Bridge"
DESCRIPTION = "Receives Galaxy BS44 weighing labels and forwards them to Kalika ERP."
DEFAULT_CONFIG = Path(r"C:\ProgramData\Kalika\WeighingBridge\config.toml")
STOP_POLL_MS = 1000
START_WAIT_HINT_MS = 15000


def _load_service_config() -> BridgeConfig:
    path = os.environ.get("KALIKA_BRIDGE_CONFIG", str(DEFAULT_CONFIG))
    return load_config(path)


def _log(message: str) -> None:
    if servicemanager is not None:  # pragma: no cover - Windows service only
        servicemanager.LogInfoMsg(message)


def _log_error(message: str) -> None:
    if servicemanager is not None:  # pragma: no cover - Windows service only
        servicemanager.LogErrorMsg(message)


if all(module is not None for module in
       (win32event, win32service, win32serviceutil)):  # pragma: no cover - Windows only

    class WeighingBridgeService(win32serviceutil.ServiceFramework):
        _svc_name_ = SERVICE_NAME
        _svc_display_name_ = DISPLAY_NAME
        _svc_description_ = DESCRIPTION

        def __init__(self, args):
            super().__init__(args)
            self.stop_event = win32event.CreateEvent(None, 0, 0, None)
            self.bridge: WeighingBridge | None = None
            self._stop_wait_ms = START_WAIT_HINT_MS

        def SvcRun(self):  # noqa: N802 - pywin32 entrypoint
            self.ReportServiceStatus(
                win32service.SERVICE_START_PENDING,
                waitHint=START_WAIT_HINT_MS,
            )
            try:
                self.SvcDoRun()
            except Exception as exc:
                _log_error(f"Bridge service failed: {exc}")
                self.ReportServiceStatus(
                    win32service.SERVICE_STOPPED, win32ExitCode=1
                )
            else:
                self.ReportServiceStatus(win32service.SERVICE_STOPPED)

        def SvcDoRun(self):  # noqa: N802 - pywin32 entrypoint
            try:
                config = _load_service_config()
                self._stop_wait_ms = max(
                    START_WAIT_HINT_MS,
                    int((config.erp.timeout_seconds + 5) * 1000),
                )
                self.bridge = WeighingBridge(config)
                self.bridge.start()
                self.ReportServiceStatus(win32service.SERVICE_RUNNING)
                _log("Kalika Bridge service started")

                # Poll instead of waiting forever so that a stop/shutdown sent
                # very early is still handled by the same loop.
                while win32event.WaitForSingleObject(
                    self.stop_event, STOP_POLL_MS
                ) != win32event.WAIT_OBJECT_0:
                    pass
            finally:
                self._stop_bridge()

        def _stop_bridge(self) -> None:
            if self.bridge is None:
                return
            self.ReportServiceStatus(
                win32service.SERVICE_STOP_PENDING,
                waitHint=self._stop_wait_ms,
            )
            done = threading.Event()

            def worker() -> None:
                try:
                    self.bridge.stop()
                finally:
                    done.set()

            threading.Thread(target=worker, name="bridge-service-stop",
                             daemon=True).start()
            while not done.wait(STOP_POLL_MS / 1000):
                # Keep the SCM informed while the forwarder drains up to
                # erp.timeout_seconds + 1 seconds during shutdown.
                self.ReportServiceStatus(
                    win32service.SERVICE_STOP_PENDING,
                    waitHint=self._stop_wait_ms,
                )
            _log("Kalika Bridge service stopped")

        def SvcStop(self):  # noqa: N802 - pywin32 entrypoint
            self.ReportServiceStatus(
                win32service.SERVICE_STOP_PENDING,
                waitHint=self._stop_wait_ms,
            )
            win32event.SetEvent(self.stop_event)

        def SvcShutdown(self):  # noqa: N802 - pywin32 entrypoint
            self.SvcStop()

    SERVICE_CLASS = WeighingBridgeService
    # pythonservice.exe imports this string from the service registry entry.
    # Passing None to InstallService leaves the PythonClass value unset.
    SERVICE_CLASS_STRING = (
        f"{WeighingBridgeService.__module__}.{WeighingBridgeService.__name__}"
    )
else:
    SERVICE_CLASS = None  # type: ignore[assignment]
    SERVICE_CLASS_STRING = ""


def service_available() -> bool:
    return SERVICE_CLASS is not None


def install_service() -> None:
    if not service_available():
        raise ConfigError("Windows Service support requires Windows + pywin32")
    win32serviceutil.InstallService(
        SERVICE_CLASS_STRING,
        SERVICE_NAME,
        DISPLAY_NAME,
        startType=win32service.SERVICE_AUTO_START,
        description=DESCRIPTION,
    )


def update_service() -> None:
    """Refresh service registration after a code update (keeps auto-start)."""
    if not service_available():
        raise ConfigError("Windows Service support requires Windows + pywin32")
    win32serviceutil.ChangeServiceConfig(
        SERVICE_CLASS_STRING,
        SERVICE_NAME,
        startType=win32service.SERVICE_AUTO_START,
        displayName=DISPLAY_NAME,
        description=DESCRIPTION,
    )


def handle_command_line() -> None:
    if not service_available():
        raise ConfigError("Windows Service support requires Windows + pywin32")
    win32serviceutil.HandleCommandLine(SERVICE_CLASS)
