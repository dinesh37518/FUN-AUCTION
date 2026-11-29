from functools import lru_cache
import json
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    app_name: str = "IPL Auction Arena API"
    app_version: str = "0.1.0"
    environment: str = "development"
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )
    database_url: str | None = None
    test_database_url: str | None = None
    redis_url: str | None = None
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout: int = 30
    db_pool_recycle: int = 1800
    db_echo: bool = False
    supabase_url: str | None = None
    supabase_jwks_url: str | None = None
    supabase_jwt_secret: str | None = None
    supabase_jwt_public_key_pem: str | None = None
    supabase_jwt_issuer: str | None = None
    supabase_jwt_audience: str = "authenticated"
    dev_allow_header_auth: bool = False
    timeout_worker_enabled: bool = True
    timeout_worker_interval_seconds: float = 2.0
    redis_pubsub_enabled: bool = True
    redis_socket_timeout_seconds: float = 2.0
    redis_socket_connect_timeout_seconds: float = 1.5
    ws_max_connections_per_room: int = 100
    ws_max_connections_per_user: int = 5
    ws_rate_limit_messages: int = 30
    ws_rate_limit_window_seconds: int = 10
    ws_acl_recheck_seconds: float = 15.0
    ws_handshake_buffer_max: int = 512
    ws_require_origin: bool = False
    http_rate_limit_enabled: bool = True
    http_rate_limit_window_seconds: int = 60
    http_rate_limit_read_max: int = 600
    http_rate_limit_bid_max: int = 240
    http_rate_limit_write_max: int = 60
    rules_admin_user_ids: Annotated[list[str], NoDecode] = Field(default_factory=list)
    presence_ttl_seconds: int = 30
    presence_heartbeat_seconds: float = 10.0
    outbox_worker_enabled: bool = True
    outbox_poll_interval_seconds: float = 1.0
    analysis_worker_enabled: bool = True
    analysis_worker_interval_seconds: float = 1.5
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_timeout_seconds: float = 25.0
    gemini_max_retries: int = 2

    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("cors_origins", "rules_admin_user_ids", mode="before")
    @classmethod
    def parse_string_list(cls, value: object) -> list[str]:
        """Accept either a JSON list or a comma-separated string of entries."""
        if value is None:
            return []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in raw.split(",") if item.strip()]
        raise ValueError("Setting must be a list or comma-separated string")


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
