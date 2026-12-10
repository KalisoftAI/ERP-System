"""Application configuration loaded from environment / .env file."""
from pathlib import Path
from urllib.parse import quote_plus
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "Kalika Enterprises ERP"
    APP_VERSION: str = "1.0.0"
    APP_ENV: str = "production"
    DEBUG: bool = False
    API_PREFIX: str = "/api"

    # ---- Database ----
    # Cloud Run + Cloud SQL: DATABASE_URL is set via env var (Cloud SQL Auth Proxy socket).
    # Local dev: falls back to local PostgreSQL via .env or local default.
    DATABASE_URL: str = ""

    # ---- Cloud SQL (populated by Cloud Run env or .env for local dev) ----
    CLOUD_SQL_CONNECTION_NAME: str = ""
    CLOUD_SQL_DB_NAME: str = "kalika_erp"
    CLOUD_SQL_DB_USER: str = "kalika_app"
    CLOUD_SQL_DB_PASS: str = ""

    # ---- JWT / session ----
    JWT_SECRET: str = "change-me-in-production"
    JWT_ALGORITHM: str = "HS256"
    # Absolute session lifetime (a token can never be used past this age).
    JWT_EXPIRE_MINUTES: int = 480
    # Inactivity window: the client signs the user out after this much idle
    # time. Kept below JWT_EXPIRE_MINUTES so inactivity is the primary expiry.
    SESSION_INACTIVITY_MINUTES: int = 30
    ACCESS_TOKEN_NAME: str = "kalika_access"

    # ---- OAuth / SSO (Google OIDC) ----
    SSO_ENABLED: bool = False
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_OIDC_ISSUER: str = "https://accounts.google.com"
    GOOGLE_REDIRECT_URI: str = ""
    OAUTH_STATE_TTL_SECONDS: int = 600

    # ---- Security hardening ----
    LOGIN_MAX_FAILURES: int = 5
    LOGIN_LOCKOUT_MINUTES: int = 15
    PASSWORD_MIN_LENGTH: int = 10
    UPLOAD_MAX_BYTES: int = 10 * 1024 * 1024

    # ---- GCS ----
    GCS_BUCKET: str = "kalisoftai-datahub"
    GCS_EXCEL_FILE: str = "Kalika_inventory/Daily Report Aug-26.xlsx"
    GCS_STAMP_FILE: str = "Kalika_inventory/stamp.png"
    KALIFLOW_GCS_BUCKET: str = "sales-crm"
    KALIFLOW_GCS_OBJECT: str = "assets/Html-data/Kaliflow - Kalika Enterprises 3D Manufacturing Dashboard (18).html"
    KALIFLOW_VIDEO_OBJECT: str = "assets/Videos/ScreenVideo_20261123_064013.mp4"
    KALIFLOW_LOGO_OBJECT: str = "assets/Kalika-Logo.png"
    KALIFLOW_SOFT_LOGO_OBJECT: str = "assets/KalisoftAI Logo - 1.png"
    KALIFLOW_CACHE_SECONDS: int = 300
    GOOGLE_APPLICATION_CREDENTIALS: str | None = None
    REPORT_DIR: Path = BASE_DIR / "reports"

    # ---- Durable logging ----
    LOG_DIR: Path = Path("data/logs")
    LOG_FILE_NAME: str = "kalika-erp.jsonl"
    LOG_LEVEL: str = "INFO"
    LOG_MAX_BYTES: int = 10 * 1024 * 1024
    LOG_BACKUP_COUNT: int = 10
    GCS_LOG_UPLOAD_ENABLED: bool = True
    GCS_LOG_PREFIX: str = "Kalika_inventory/Logs"
    GCS_LOG_UPLOAD_INTERVAL_SECONDS: int = 60

    CORS_ORIGINS: list[str] = []

    # ---- Email (Gmail SMTP) ----
    MAIL_ENABLED: bool = False
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USE_TLS: bool = True
    MAIL_USERNAME: str = ""
    MAIL_PASSWORD: str = ""
    MAIL_FROM: str = "kalikaenterprises@gmail.com"
    MAIL_FROM_NAME: str = "Kalika Enterprises"

    # ---- Weighing machine TCP receiver (Galaxy BS44 -> USR-TCP232-302) ----
    # Opt-in: no listener is opened unless explicitly enabled AND the saved
    # Machine Integration config is TCP_IP. This keeps the UI truthful
    # ("Awaiting Configuration") until the technician actually configures it.
    WEIGHING_TCP_ENABLED: bool = False
    WEIGHING_TCP_HOST: str = "0.0.0.0"          # converter connects TO this ERP host
    WEIGHING_TCP_PORT: int = 8234
    WEIGHING_TCP_ENCODING: str = "cp1252"       # TSPL CODEPAGE 1252 in the sample
    WEIGHING_TCP_MAX_FRAME_BYTES: int = 65536
    WEIGHING_TCP_IDLE_TIMEOUT_SECONDS: float = 300.0
    WEIGHING_TCP_RAW_LOG_PATH: str = ""          # empty = no raw frame file
    WEIGHING_TCP_LOG_HEX_BYTES: int = 4096      # per-line hex cap in the raw log

    # ---- Standalone Python Bridge service credential ----
    # Set WEIGHING_BRIDGE_TOKEN (or its SHA-256 digest) from Secret Manager.
    # Never commit either value to source control.
    WEIGHING_BRIDGE_TOKEN: str = ""
    WEIGHING_BRIDGE_TOKEN_SHA256: str = ""

    @property
    def database_url(self) -> str:
        """Resolve DATABASE_URL with Cloud SQL socket support."""
        # 1. Explicit DATABASE_URL env var takes full precedence (local dev or direct connection)
        if self.DATABASE_URL:
            return self.DATABASE_URL

        # 2. Cloud SQL Auth Proxy socket (Cloud Run / gcloud proxy)
        #    Format: postgresql+psycopg2://user:pass@localhost/dbname?host=/cloudsql/INSTANCE_CONNECTION_NAME
        if self.CLOUD_SQL_CONNECTION_NAME and self.CLOUD_SQL_DB_PASS:
            return (
                f"postgresql+psycopg2://{quote_plus(self.CLOUD_SQL_DB_USER)}:{quote_plus(self.CLOUD_SQL_DB_PASS)}"
                f"@localhost/{self.CLOUD_SQL_DB_NAME}"
                f"?host=/cloudsql/{self.CLOUD_SQL_CONNECTION_NAME}"
            )

        # 3. Nothing configured — fail fast rather than silently try a local
        #    dev database with baked-in credentials (never ship those).
        raise RuntimeError(
            "No database configuration. Set DATABASE_URL (local dev), or "
            "CLOUD_SQL_CONNECTION_NAME with CLOUD_SQL_DB_NAME, CLOUD_SQL_DB_USER "
            "and CLOUD_SQL_DB_PASS (Cloud Run)."
        )

    @property
    def report_dir(self) -> Path:
        """Resolve REPORT_DIR, falling back to a writable dir if the configured
        path cannot be created (e.g. Cloud Run non-root user hitting root paths)."""
        try:
            self.REPORT_DIR.mkdir(parents=True, exist_ok=True)
            return self.REPORT_DIR
        except PermissionError:
            fallback = Path("/tmp/reports")
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback


settings = Settings()