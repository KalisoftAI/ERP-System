"""Configuration loading for the standalone Kalika Weighing Bridge.

The Bridge is configured from a TOML file. ERP credentials are never read from
source code. Supported token providers:

  * ``env``  — read a process/system environment variable (recommended for a
                Windows Service installed by the supplied PowerShell script).
  * ``dpapi``— decrypt a Windows DPAPI-protected base64 blob from a file.
  * ``text`` — literal token in the config file; LOCAL TESTING ONLY.

No ERP database, ORM, router, or business-service imports exist in this module.
"""
from __future__ import annotations

import base64
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(RuntimeError):
    """Raised for invalid or incomplete Bridge configuration."""


@dataclass(frozen=True)
class ServerConfig:
    host: str = "0.0.0.0"
    port: int = 8234
    encoding: str = "cp1252"
    max_frame_bytes: int = 65536
    idle_timeout_seconds: float = 300.0
    allowed_client_ips: tuple[str, ...] = ()


@dataclass(frozen=True)
class ErpConfig:
    base_url: str = "http://127.0.0.1:8000"
    api_path: str = "/production/machine/bridge/transactions"
    token_provider: str = "env"
    token_env: str = "KALIKA_BRIDGE_TOKEN"
    token: str = ""
    token_file: Path | None = None
    bridge_id: str = "office-pc-bs44"
    timeout_seconds: float = 15.0
    verify_tls: bool = True
    heartbeat_interval_seconds: float = 30.0

    @property
    def url(self) -> str:
        return self.base_url.rstrip("/") + "/" + self.api_path.lstrip("/")

    @property
    def heartbeat_url(self) -> str:
        """Monitoring endpoint derived from the transactions API path prefix.

        ``/production/machine/bridge/transactions`` maps to the sibling
        ``/production/machine/bridge/heartbeat`` without a separate config
        value to keep in sync.
        """
        prefix = self.api_path.strip().rstrip("/").rsplit("/", 1)[0]
        return self.base_url.rstrip("/") + prefix + "/heartbeat"


@dataclass(frozen=True)
class QueueConfig:
    db_path: Path = Path("data/queue.sqlite3")
    retry_base_seconds: float = 5.0
    retry_max_seconds: float = 300.0
    poll_seconds: float = 1.0
    max_attempts: int = 0                 # 0 = retry indefinitely
    dry_run: bool = False                 # local tests only; marks ACKED_DRY_RUN
    retention_days: int = 30               # 0 disables age-based cleanup
    retention_max_rows: int = 10000        # 0 disables count-based cleanup


@dataclass(frozen=True)
class LoggingConfig:
    level: str = "INFO"
    directory: Path = Path("logs")


@dataclass(frozen=True)
class BridgeConfig:
    server: ServerConfig = field(default_factory=ServerConfig)
    erp: ErpConfig = field(default_factory=ErpConfig)
    queue: QueueConfig = field(default_factory=QueueConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    config_path: Path | None = None
    # Dataclass default is test-friendly; load_config() defaults to production
    # so an operator must explicitly opt into insecure local-only settings.
    environment: str = "development"


def _expand(value: str) -> str:
    return os.path.expandvars(str(value))


def _resolve(base: Path, value: str | Path) -> Path:
    path = Path(_expand(str(value))).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def _as_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return tuple(item.strip() for item in value.split(",") if item.strip())
    return tuple(str(item).strip() for item in value if str(item).strip())


def _as_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{field_name} must be a TOML boolean (true/false)")
    return value


def load_config(path: str | Path) -> BridgeConfig:
    """Read and validate a TOML configuration file."""
    config_path = Path(path).expanduser().resolve()
    if not config_path.is_file():
        raise ConfigError(f"Bridge config not found: {config_path}")

    with config_path.open("rb") as handle:
        raw = tomllib.load(handle)
    base = config_path.parent

    environment = str(raw.get("environment", "production")).strip().lower()
    if environment not in {"production", "development", "test"}:
        raise ConfigError("environment must be production, development or test")

    server_raw = raw.get("server", {})
    erp_raw = raw.get("erp", {})
    queue_raw = raw.get("queue", {})
    log_raw = raw.get("logging", {})

    server = ServerConfig(
        host=_expand(server_raw.get("host", ServerConfig.host)),
        port=int(server_raw.get("port", ServerConfig.port)),
        encoding=_expand(server_raw.get("encoding", ServerConfig.encoding)),
        max_frame_bytes=int(server_raw.get("max_frame_bytes", ServerConfig.max_frame_bytes)),
        idle_timeout_seconds=float(server_raw.get(
            "idle_timeout_seconds", ServerConfig.idle_timeout_seconds)),
        allowed_client_ips=_as_tuple(server_raw.get("allowed_client_ips", ())),
    )
    if not 1 <= server.port <= 65535:
        raise ConfigError(f"Invalid TCP port: {server.port}")
    if not server.allowed_client_ips:
        raise ConfigError(
            "server.allowed_client_ips must contain the converter IP address. "
            "For laptop simulation use 127.0.0.1."
        )

    token_file_raw = erp_raw.get("token_file", "")
    bridge_id = _expand(erp_raw.get("bridge_id", ErpConfig.bridge_id)).strip()
    if not bridge_id or len(bridge_id) > 80 or any(
        char.isspace() for char in bridge_id
    ):
        raise ConfigError("erp.bridge_id must be 1-80 characters with no whitespace")
    erp = ErpConfig(
        base_url=_expand(erp_raw.get("base_url", ErpConfig.base_url)),
        api_path=_expand(erp_raw.get("api_path", ErpConfig.api_path)),
        token_provider=_expand(erp_raw.get("token_provider", ErpConfig.token_provider)).lower(),
        token_env=_expand(erp_raw.get("token_env", ErpConfig.token_env)),
        token=_expand(erp_raw.get("token", ErpConfig.token)),
        token_file=_resolve(base, token_file_raw) if token_file_raw else None,
        bridge_id=bridge_id,
        timeout_seconds=float(erp_raw.get("timeout_seconds", ErpConfig.timeout_seconds)),
        verify_tls=_as_bool(erp_raw.get("verify_tls", ErpConfig.verify_tls),
                            "erp.verify_tls"),
        heartbeat_interval_seconds=float(erp_raw.get(
            "heartbeat_interval_seconds", ErpConfig.heartbeat_interval_seconds)),
    )
    if erp.token_provider not in {"env", "dpapi", "text", "none"}:
        raise ConfigError(f"Unknown erp.token_provider: {erp.token_provider}")
    if erp.timeout_seconds <= 0:
        raise ConfigError("erp.timeout_seconds must be positive")
    if not 5.0 <= erp.heartbeat_interval_seconds <= 3600.0:
        raise ConfigError(
            "erp.heartbeat_interval_seconds must be between 5 and 3600"
        )

    queue = QueueConfig(
        db_path=_resolve(base, queue_raw.get("db_path", QueueConfig.db_path)),
        retry_base_seconds=float(queue_raw.get(
            "retry_base_seconds", QueueConfig.retry_base_seconds)),
        retry_max_seconds=float(queue_raw.get(
            "retry_max_seconds", QueueConfig.retry_max_seconds)),
        poll_seconds=float(queue_raw.get("poll_seconds", QueueConfig.poll_seconds)),
        max_attempts=int(queue_raw.get("max_attempts", QueueConfig.max_attempts)),
        dry_run=_as_bool(queue_raw.get("dry_run", QueueConfig.dry_run),
                         "queue.dry_run"),
        retention_days=int(queue_raw.get("retention_days",
                                        QueueConfig.retention_days)),
        retention_max_rows=int(queue_raw.get("retention_max_rows",
                                            QueueConfig.retention_max_rows)),
    )
    if queue.retry_base_seconds <= 0 or queue.retry_max_seconds < queue.retry_base_seconds:
        raise ConfigError("Invalid retry backoff configuration")
    if queue.poll_seconds <= 0:
        raise ConfigError("queue.poll_seconds must be positive")
    if queue.max_attempts < 0:
        raise ConfigError("queue.max_attempts cannot be negative")
    if queue.retention_days < 0:
        raise ConfigError("queue.retention_days cannot be negative")
    if queue.retention_max_rows < 0:
        raise ConfigError("queue.retention_max_rows cannot be negative")

    logging_cfg = LoggingConfig(
        level=str(log_raw.get("level", LoggingConfig.level)).upper(),
        directory=_resolve(base, log_raw.get("directory", LoggingConfig.directory)),
    )

    config = BridgeConfig(server=server, erp=erp, queue=queue,
                          logging=logging_cfg, config_path=config_path,
                          environment=environment)
    _validate_production_config(config)
    return config


def _validate_production_config(config: BridgeConfig) -> None:
    """Fail closed for settings that would expose the service credential."""
    if config.environment != "production":
        return
    if not config.erp.base_url.lower().startswith("https://"):
        raise ConfigError("production requires erp.base_url to use https://")
    if not config.erp.verify_tls:
        raise ConfigError("production requires erp.verify_tls = true")
    if config.erp.token_provider in {"text", "none"}:
        raise ConfigError(
            "production requires erp.token_provider = env or dpapi; "
            "text/none are local-test only"
        )
    if config.erp.token:
        raise ConfigError("production config must not contain erp.token")
    if config.queue.dry_run:
        raise ConfigError("production config must not enable queue.dry_run")


def get_erp_token(config: BridgeConfig) -> str:
    """Resolve the service token from the configured secure provider."""
    provider = config.erp.token_provider
    if config.environment == "production" and provider in {"text", "none"}:
        raise ConfigError(
            "refusing text/none token provider in production configuration"
        )
    if provider == "none":
        return ""
    if provider == "text":
        return config.erp.token.strip()
    if provider == "env":
        token = os.environ.get(config.erp.token_env, "").strip()
        if not token:
            raise ConfigError(
                f"Environment variable {config.erp.token_env} is empty or missing"
            )
        return token
    if provider == "dpapi":
        if config.erp.token_file is None or not config.erp.token_file.is_file():
            raise ConfigError("erp.token_file must point to a DPAPI token blob")
        try:
            from win32crypt import CryptUnprotectData  # type: ignore
        except ImportError as exc:
            raise ConfigError(
                "DPAPI token provider requires pywin32 on Windows"
            ) from exc
        try:
            encoded = config.erp.token_file.read_text(encoding="ascii").strip()
            blob = base64.b64decode(encoded, validate=True)
            token = CryptUnprotectData(blob, None, None, None, None, 0)[1]
            token = token.decode("utf-8").strip()
        except (OSError, UnicodeError, ValueError) as exc:
            raise ConfigError(f"Could not decrypt DPAPI token: {exc}") from exc
        except Exception as exc:  # win32crypt/pywin32 errors vary by version
            raise ConfigError(f"Could not decrypt DPAPI token: {exc}") from exc
        if not token:
            raise ConfigError("Decrypted DPAPI token is empty")
        return token
    raise ConfigError(f"Unknown erp.token_provider: {provider}")
