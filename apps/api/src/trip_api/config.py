from __future__ import annotations

import base64
import os
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from trip_object_store import GOLD_DUCKDB_KEY, ObjectStoreConfig

_PLACEHOLDER_TOKEN_KEY = "A" * 43 + "="


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def __init__(self, **values: Any) -> None:
        if (
            values.get("app_env") == "production"
            and "s3_secret_access_key" not in values
            and "S3_SECRET_ACCESS_KEY" not in os.environ
            and values.get("object_store_backend") != "s3"
        ):
            values["s3_secret_access_key"] = ""
        super().__init__(**values)

    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    dev_auth_enabled: bool = True
    registration_enabled: bool = True
    turnstile_site_key: str = ""
    turnstile_secret_key: str = ""
    public_base_url: str = "http://localhost:5173"

    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "noreply@trip-animator.local"
    smtp_use_tls: bool = True
    email_verification_ttl_hours: int = Field(default=24, ge=1, le=168)
    password_reset_ttl_minutes: int = Field(default=60, ge=5, le=1440)

    database_url: str = (
        "postgresql+psycopg://trip_app:dev-postgres-password-change-me@localhost:5432/trip_animator"
    )
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=200)
    db_isolated_pool_size: int = Field(default=4, ge=1, le=50)
    db_isolated_max_overflow: int = Field(default=4, ge=0, le=50)
    db_pool_timeout_s: int = Field(default=30, ge=1, le=300)
    db_pool_recycle_s: int = Field(default=1800, ge=60, le=86400)

    session_secret: str = ""
    session_cookie_name: str = "trip_session"
    session_ttl_hours: int = 168
    token_encryption_key: str = ""
    allowed_origins_raw: str = Field(
        default="http://localhost:5173,http://localhost:8080",
        alias="ALLOWED_ORIGINS",
    )

    object_store_backend: Literal["local", "s3"] = "local"
    local_object_store_dir: str = "./data/objects"
    gold_output_dir: str = "./data/gold"
    gold_s3_key: str = GOLD_DUCKDB_KEY
    gold_sync_interval_s: float = Field(default=60.0, ge=0.0, le=3600.0)
    s3_endpoint_url: str = "http://localhost:9000"
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_bucket: str = "trip-animator"
    s3_region: str = "us-east-1"

    marked_trails_base_url: str = ""
    render_base_url: str = "http://localhost:5173"

    strava_client_id: str = ""
    strava_client_secret: str = ""
    strava_redirect_uri: str = "http://localhost:5173/strava/callback"
    strava_verify_token: str = ""
    strava_webhook_subscription_id: int | None = Field(default=None, ge=1)
    strava_api_base_url: str = "https://www.strava.com"
    strava_daily_sync_interval_s: int = Field(default=86_400, ge=60, le=604_800)
    strava_login_sync_cooldown_s: int = Field(default=900, ge=0, le=86_400)
    strava_manual_sync_limit: int = Field(default=3, ge=1, le=100)
    strava_manual_sync_window_s: int = Field(default=3_600, ge=60, le=86_400)
    reuse_status_budget_s: float = Field(default=5.0, ge=0, le=60)
    reuse_backfill_batch_size: int = Field(default=100, ge=1, le=10_000)
    reuse_backfill_budget_s: float = Field(default=20.0, ge=0, le=600)

    visual_crossing_api_key: str = ""
    weather_sync_budget_s: float = Field(default=20.0, ge=0.0)

    google_auth_client_id: str = ""
    google_auth_client_secret: str = ""
    google_auth_redirect_uri: str = "http://localhost:5173/auth/google/callback"

    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = "http://localhost:5173/google-photos/callback"

    render_retention_days: int = Field(default=7, ge=1, le=3650)
    render_backend: Literal["local", "aws_sfn_lambda"] = "local"
    aws_region: str = "us-east-1"
    render_aws_region: str = Field(default="", repr=False, exclude=True)
    render_aws_state_machine_arn: str = ""
    render_aws_staging_bucket: str = ""
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    render_aws_access_key_id: str = Field(default="", repr=False, exclude=True)
    render_aws_secret_access_key: str = Field(default="", repr=False, exclude=True)
    render_aws_endpoint_url: str = ""
    render_callback_base_url: str = ""
    render_callback_secret: str = ""
    render_remote_chunk_threshold_frames: int = Field(default=300, ge=1, le=100_000)
    render_remote_chunk_size_frames: int = Field(default=200, ge=1, le=10_000)
    render_remote_preroll_frames: int = Field(default=15, ge=0, le=300)
    render_remote_dispatch_interval_s: float = Field(default=2.0, ge=0.0, le=300.0)
    render_remote_max_attempts: int = Field(default=3, ge=1, le=20)
    render_remote_max_inflight: int = Field(default=3, ge=1, le=100)
    max_projects_per_user: int = Field(default=25, ge=1, le=10_000)
    max_stages_per_project: int = Field(default=30, ge=1, le=1_000)
    max_active_renders_per_user: int = Field(default=1, ge=1, le=100)
    server_render_max_duration_s: float = Field(default=120.0, ge=1.0, le=600.0)
    server_render_max_fps_local: int = Field(default=30, ge=1, le=120)
    server_render_max_fps_remote: int = Field(default=60, ge=1, le=120)
    rate_limit_retention_hours: int = Field(default=24, ge=1, le=8760)
    metrics_token: str = ""

    cost_aws_lambda_gb_second_usd: float = Field(default=0.0000166667, ge=0.0, le=1.0)
    cost_aws_lambda_request_usd: float = Field(default=0.0000002, ge=0.0, le=1.0)
    cost_aws_sfn_transition_usd: float = Field(default=0.000025, ge=0.0, le=1.0)
    cost_aws_lambda_default_memory_mb: int = Field(default=10240, ge=128, le=65536)
    cost_local_render_hour_usd: float = Field(default=0.0, ge=0.0, le=1000.0)
    cost_weather_record_usd: float = Field(default=0.0001, ge=0.0, le=1.0)

    rate_limit_login_max: int = 10
    rate_limit_login_account_max: int = 10
    rate_limit_login_window_s: int = 60
    rate_limit_register_max: int = 10
    rate_limit_register_account_max: int = 5
    rate_limit_register_window_s: int = 60
    rate_limit_verify_email_max: int = 20
    rate_limit_verify_email_window_s: int = 60
    rate_limit_resend_verification_max: int = 5
    rate_limit_resend_verification_account_max: int = 3
    rate_limit_resend_verification_window_s: int = 60
    rate_limit_forgot_password_max: int = 5
    rate_limit_forgot_password_account_max: int = 3
    rate_limit_forgot_password_window_s: int = 60
    rate_limit_reset_password_max: int = 10
    rate_limit_reset_password_window_s: int = 60
    rate_limit_google_auth_max: int = 20
    rate_limit_google_auth_window_s: int = 60
    rate_limit_gpx_max: int = 20
    rate_limit_gpx_window_s: int = 60
    rate_limit_photo_max: int = 60
    rate_limit_photo_window_s: int = 60
    rate_limit_strava_import_max: int = 60
    rate_limit_strava_import_window_s: int = 60
    rate_limit_strava_webhook_max: int = 60
    rate_limit_strava_webhook_window_s: int = 60
    rate_limit_share_max: int = 120
    rate_limit_share_window_s: int = 60
    rate_limit_render_max: int = 10
    rate_limit_render_window_s: int = 60
    rate_limit_voucher_redeem_max: int = 10
    rate_limit_voucher_redeem_window_s: int = 900
    rate_limit_weather_sync_max: int = 10
    rate_limit_weather_sync_window_s: int = 3600

    @field_validator("marked_trails_base_url")
    @classmethod
    def _validate_marked_trails_base_url(cls, value: str) -> str:
        # Empty turns the overlay off. The browser fetches from this base, so only the app's
        # own origin or an HTTPS host is accepted; browsers read a leading "/\" as "//".
        value = value.strip()
        if not value:
            return ""
        parsed = urlsplit(value)
        root_relative = value.startswith("/") and not parsed.scheme and not parsed.netloc
        https_host = parsed.scheme == "https" and bool(parsed.netloc)
        if (
            "\\" in value
            or parsed.query
            or parsed.fragment
            or ".." in unquote(parsed.path).split("/")
            or not (root_relative or https_host)
        ):
            raise ValueError(
                "marked_trails_base_url must be empty, a root-relative path or an https URL"
            )
        return value

    @field_validator("strava_webhook_subscription_id", mode="before")
    @classmethod
    def _empty_subscription_id_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    map_tile_allowlist_raw: str = Field(
        default="https://tiles.openfreemap.org",
        alias="MAP_TILE_ALLOWLIST",
    )

    @property
    def google_auth_enabled(self) -> bool:
        return bool(self.google_auth_client_id.strip() and self.google_auth_client_secret.strip())

    @property
    def google_auth_allowed_hosts(self) -> frozenset[str]:
        return frozenset({"oauth2.googleapis.com", "www.googleapis.com"})

    @property
    def turnstile_enabled(self) -> bool:
        return bool(self.turnstile_site_key.strip() and self.turnstile_secret_key.strip())

    @property
    def turnstile_allowed_hosts(self) -> frozenset[str]:
        return frozenset({"challenges.cloudflare.com"})

    @property
    def allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins_raw.split(",") if o.strip()]

    @property
    def map_tile_hosts(self) -> frozenset[str]:
        hosts: set[str] = set()
        for item in self.map_tile_allowlist_raw.split(","):
            cleaned = item.strip()
            if "://" in cleaned:
                cleaned = cleaned.split("://", 1)[1]
            cleaned = cleaned.split("/", 1)[0].split(":", 1)[0].lower()
            if cleaned:
                hosts.add(cleaned)
        return frozenset(hosts)

    @property
    def strava_allowed_hosts(self) -> frozenset[str]:
        return frozenset({"www.strava.com"})

    @property
    def decoded_encryption_key(self) -> bytes:
        try:
            raw = base64.urlsafe_b64decode(self.token_encryption_key.encode("ascii"))
        except Exception as exc:
            raise ValueError("TOKEN_ENCRYPTION_KEY must be valid URL-safe base64") from exc
        if len(raw) != 32:
            raise ValueError("TOKEN_ENCRYPTION_KEY must decode to exactly 32 bytes")
        return raw

    @model_validator(mode="after")
    def _reject_renamed_render_aws_keys(self) -> Settings:
        for old, new, value in (
            ("RENDER_AWS_REGION", "AWS_REGION", self.render_aws_region),
            ("RENDER_AWS_ACCESS_KEY_ID", "AWS_ACCESS_KEY_ID", self.render_aws_access_key_id),
            (
                "RENDER_AWS_SECRET_ACCESS_KEY",
                "AWS_SECRET_ACCESS_KEY",
                self.render_aws_secret_access_key,
            ),
        ):
            if value.strip():
                raise ValueError(f"{old} was renamed to {new}; rename it in .env")
        return self

    @model_validator(mode="after")
    def enforce_security_invariants(self) -> Settings:
        if self.app_env != "production":
            if not self.session_secret:
                self.session_secret = secrets.token_urlsafe(32)
            if not self.token_encryption_key:
                self.token_encryption_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")

        _ = self.decoded_encryption_key
        if len(self.session_secret) < 32:
            raise ValueError("SESSION_SECRET must be at least 32 characters")

        has_turnstile_site = bool(self.turnstile_site_key.strip())
        has_turnstile_secret = bool(self.turnstile_secret_key.strip())
        if has_turnstile_site != has_turnstile_secret:
            raise ValueError(
                "TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY must both be set or both omitted"
            )

        has_google_auth_id = bool(self.google_auth_client_id.strip())
        has_google_auth_secret = bool(self.google_auth_client_secret.strip())
        if has_google_auth_id != has_google_auth_secret:
            raise ValueError(
                "GOOGLE_AUTH_CLIENT_ID and GOOGLE_AUTH_CLIENT_SECRET must both be set "
                "or both omitted"
            )
        if has_google_auth_id and not self.google_auth_redirect_uri.strip():
            raise ValueError("GOOGLE_AUTH_REDIRECT_URI is required when Google sign-in is enabled")

        if self.app_env == "production":
            if self.dev_auth_enabled:
                raise ValueError("DEV_AUTH_ENABLED must be false in production")
            if self.registration_enabled and not self.smtp_host.strip():
                raise ValueError(
                    "SMTP_HOST is required in production when REGISTRATION_ENABLED is true"
                )
            if self.google_auth_enabled and not self.google_auth_redirect_uri.strip().startswith(
                "https://"
            ):
                raise ValueError("GOOGLE_AUTH_REDIRECT_URI must use https:// in production")
            if self.session_secret.startswith("dev-only-"):
                raise ValueError("Default development SESSION_SECRET is forbidden in production")
            if self.token_encryption_key == _PLACEHOLDER_TOKEN_KEY:
                raise ValueError("Default TOKEN_ENCRYPTION_KEY is forbidden in production")
            if "dev-postgres-password-change-me" in self.database_url:
                raise ValueError(
                    "Default development DATABASE_URL password is forbidden in production"
                )
            if "minioadmin-change-me" in self.s3_secret_access_key:
                raise ValueError("Default S3_SECRET_ACCESS_KEY is forbidden in production")
            if "*" in self.allowed_origins:
                raise ValueError("Wildcard ALLOWED_ORIGINS ('*') is forbidden in production")
            has_s3_key = bool(self.s3_access_key_id.strip())
            has_s3_secret = bool(self.s3_secret_access_key.strip())
            if self.object_store_backend == "s3" and (has_s3_key != has_s3_secret):
                raise ValueError(
                    "S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY must both be set or both omitted "
                    "for IAM role credentials when OBJECT_STORE_BACKEND=s3"
                )
            callback_base = self.render_callback_base_url.strip()
            callback_secret = self.render_callback_secret.strip()
            if callback_secret and len(callback_secret) < 32:
                raise ValueError(
                    "RENDER_CALLBACK_SECRET must be at least 32 characters in production"
                )
            if callback_base:
                if not callback_base.startswith("https://"):
                    raise ValueError("RENDER_CALLBACK_BASE_URL must use https:// in production")
                if len(callback_secret) < 32:
                    raise ValueError(
                        "RENDER_CALLBACK_SECRET must be at least 32 characters in production "
                        "when RENDER_CALLBACK_BASE_URL is set"
                    )
            if self.render_backend == "aws_sfn_lambda":
                if not self.render_aws_state_machine_arn.strip():
                    raise ValueError(
                        "RENDER_AWS_STATE_MACHINE_ARN is required in production when "
                        "RENDER_BACKEND=aws_sfn_lambda"
                    )
                if not self.render_aws_staging_bucket.strip():
                    raise ValueError(
                        "RENDER_AWS_STAGING_BUCKET is required in production when "
                        "RENDER_BACKEND=aws_sfn_lambda"
                    )
                has_aws_key = bool(self.aws_access_key_id.strip())
                has_aws_secret = bool(self.aws_secret_access_key.strip())
                if has_aws_key != has_aws_secret:
                    raise ValueError(
                        "AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY must both be "
                        "set or both omitted for IAM role credentials"
                    )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


def object_store_config(cfg: Settings) -> ObjectStoreConfig:
    """Map the API settings onto the shared `ObjectStoreConfig`."""
    return ObjectStoreConfig(
        backend=cfg.object_store_backend,
        local_dir=Path(cfg.local_object_store_dir),
        s3_bucket=cfg.s3_bucket,
        s3_endpoint_url=cfg.s3_endpoint_url,
        s3_access_key_id=cfg.s3_access_key_id,
        s3_secret_access_key=cfg.s3_secret_access_key,
        s3_region=cfg.s3_region,
    )
