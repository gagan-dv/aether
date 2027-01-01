from functools import lru_cache
import ipaddress
import json
import re
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and backend/.env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "Aether Control Plane"
    environment: str = "development"
    api_port: int = 8000
    lan_discovery_enabled: bool = True
    lan_discovery_port: int = 37020
    database_url: str = (
        "postgresql+asyncpg://aether:aether_dev_password@127.0.0.1:5432/aether"
    )
    jwt_secret_key: str = "dev-only-change-me-use-at-least-32-random-bytes"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 24 * 7
    worker_heartbeat_timeout_seconds: int = 30
    worker_lost_grace_seconds: int = 15
    job_sweeper_interval_seconds: int = 10
    abandoned_upload_ttl_seconds: int = 3600
    approved_offline_grace_seconds: int = 120
    friend_request_ttl_hours: int = 72
    job_approval_ttl_minutes: int = 30
    artifact_retention_days: int = 14
    max_archive_size_bytes: int = 512 * 1024 * 1024
    s3_endpoint_url: str = "http://127.0.0.1:9000"
    s3_public_endpoint_url: str | None = None
    s3_access_key: str = "aether_rustfs_access"
    s3_secret_key: str = "aether_rustfs_secret"
    s3_bucket_name: str = "aether-artifacts"
    s3_region: str = "us-east-1"
    headscale_url: str | None = None
    headscale_api_key: str | None = None
    headscale_user_id: str | None = None
    headscale_user: str = "aether-peers"
    cors_origins: Annotated[list[str], NoDecode] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "file://",
        "null",
    ]
    cors_origin_regex: str | None = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
    trusted_proxy_cidrs: Annotated[list[str], NoDecode] = [
        "127.0.0.1/32",
        "::1/128",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
    ]

    @property
    def is_auto_s3_public_endpoint(self) -> bool:
        """Return True when S3_PUBLIC_ENDPOINT_URL is configured for automatic per-request derivation."""
        return (self.s3_public_endpoint_url or "").strip().lower() == "auto"

    @property
    def effective_s3_public_endpoint_url(self) -> str:
        """Return normalized public S3 endpoint URL, falling back to internal s3_endpoint_url."""
        public = (self.s3_public_endpoint_url or "").strip().rstrip("/")
        if public and public.lower() != "auto":
            return public
        return self.s3_endpoint_url.strip().rstrip("/")

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> list[str]:
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                parsed = json.loads(raw)
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in raw.split(",") if item.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return []

    @field_validator("cors_origin_regex", mode="before")
    @classmethod
    def validate_cors_origin_regex(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned:
            return None
        re.compile(cleaned)
        return cleaned

    @field_validator("trusted_proxy_cidrs", mode="before")
    @classmethod
    def parse_trusted_proxy_cidrs(cls, value: object) -> list[str]:
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                items = [str(item).strip() for item in json.loads(raw) if str(item).strip()]
            else:
                items = [item.strip() for item in raw.split(",") if item.strip()]
        elif isinstance(value, list):
            items = [str(item).strip() for item in value if str(item).strip()]
        else:
            raise ValueError("trusted_proxy_cidrs must be a list or comma-separated string.")
        return [str(ipaddress.ip_network(item, strict=False)) for item in items]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
