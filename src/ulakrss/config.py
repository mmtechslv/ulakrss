"""Application configuration loaded from environment variables."""

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from ulakrss import __version__


class Settings(BaseSettings):
    """Central settings for both the API server and background worker."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "UlakRSS"
    app_base_url: str = "http://localhost:8000"
    api_public_url: str = ""
    cors_allowed_origins: str = ""
    enable_api_docs: bool = True
    serve_web_ui: bool = True
    debug: bool = False

    # Standalone zero-secret MCP server upstream API settings
    ulakrss_api_url: str = "http://127.0.0.1:8000"
    mcp_upstream_timeout_seconds: float = 60.0

    # Dual-DB configuration: SQLite (default) or PostgreSQL (postgresql+asyncpg://...)
    database_url: str = "sqlite+aiosqlite:///./data/ulakrss.db"
    db_echo: bool = False

    # Security & Encryption (Fernet key; never logged)
    encryption_key: SecretStr = Field(
        default=SecretStr(""),
        description="URL-safe base64 32-byte Fernet key for encrypting secrets & cookies.",
    )
    session_cookie_name: str = "ulakrss_session"
    session_cookie_secure: bool = True
    session_cookie_domain: str = ""
    session_ttl_seconds: int = 60 * 60 * 24 * 7  # 7 days
    oidc_state_cookie_name: str = "ulakrss_oidc_state"
    oidc_state_ttl_seconds: int = 600  # 10 minutes

    # OIDC Discovery & Client Configuration
    oidc_issuer_url: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    oidc_redirect_uri: str | None = None
    oidc_scopes: str = "openid email profile"

    # Mobile / Flutter JWT & Rotating Refresh Token Configuration
    mobile_oidc_redirect_uris: str = "ulakrss://auth/callback"
    jwt_access_ttl_seconds: int = 900  # 15 minutes
    refresh_token_ttl_seconds: int = 60 * 60 * 24 * 30  # 30 days

    # Local Main-Admin Sign-In (separate endpoint + IP allowlist)
    admin_username: str | None = None
    admin_password: SecretStr | None = None
    admin_login_allowed_ips: str = "127.0.0.1/32,::1/128"
    trusted_proxy_ips: str = ""
    auth_rate_limit_max_attempts: int = 10
    auth_rate_limit_window_seconds: int = 300

    # Outbound LLM Policy (operator-approved private/internal LLM endpoints)
    llm_allowed_private_endpoints: str = ""

    # Worker & Polite Feed Polling Configuration
    worker_poll_interval_seconds: int = 30
    worker_stale_job_seconds: int = 900  # 15 minutes before stuck generating jobs fail
    feed_default_refresh_minutes: int = 15
    feed_max_backoff_minutes: int = 24 * 60
    feed_fetch_batch_size: int = 10
    http_timeout_seconds: float = 15.0
    http_max_redirects: int = 5
    http_max_response_bytes: int = 10 * 1024 * 1024  # 10 MiB
    http_user_agent: str = f"UlakRSS/{__version__} (+https://github.com/mmtechslv/ulakrss)"

    # Opt-In Web Page PDF Archiving (docs/SPEC.md Section 8)
    archive_global_auto_enabled: bool = False
    archive_storage_backend: str = "filesystem"  # "filesystem" | "s3"
    archive_local_path: str = "./data/archives"
    s3_endpoint_url: str | None = None
    s3_bucket: str | None = None
    s3_region: str = "us-east-1"
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")

    @property
    def effective_oidc_redirect_uri(self) -> str:
        if self.oidc_redirect_uri:
            return self.oidc_redirect_uri
        origin = (self.api_public_url or self.app_base_url).rstrip("/")
        return f"{origin}/api/v1/auth/oidc/callback"

    @property
    def allowed_cors_origins(self) -> list[str]:
        origins = [item.strip() for item in self.cors_allowed_origins.split(",") if item.strip()]
        if self.api_public_url and self.app_base_url:
            web_origin = self.app_base_url.rstrip("/")
            if web_origin and web_origin not in origins:
                origins.append(web_origin)
        return origins

    @property
    def allowed_mobile_redirect_uris(self) -> set[str]:
        return {
            item.strip()
            for item in self.mobile_oidc_redirect_uris.split(",")
            if item.strip()
        }

    @property
    def admin_allowed_ip_entries(self) -> list[str]:
        return [
            item.strip()
            for item in self.admin_login_allowed_ips.split(",")
            if item.strip()
        ]

    @property
    def trusted_proxy_ip_entries(self) -> list[str]:
        return [
            item.strip()
            for item in self.trusted_proxy_ips.split(",")
            if item.strip()
        ]

    @property
    def allowed_llm_private_endpoints(self) -> tuple[str, ...]:
        return tuple(
            item.strip()
            for item in self.llm_allowed_private_endpoints.split(",")
            if item.strip()
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
