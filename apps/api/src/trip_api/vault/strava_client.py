"""Strava HTTP calls for Vault sync: token lookup, rate-limit handling and requests."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy.orm import Session

from trip_api.config import Settings
from trip_api.db import (
    OAuthConnection,
    VaultSyncState,
)
from trip_api.deps import ensure_utc
from trip_api.security import (
    validate_outbound_url,
)
from trip_api.strava_oauth import (
    StravaOAuthError,
    StravaTransientError,
    ensure_valid_strava_access_token,
)
from trip_api.vault.types import (
    RateLimitInfo,
    VaultSyncTransientError,
    VaultSyncUpstreamError,
)

logger = logging.getLogger(__name__)


def _default_http_client() -> httpx.Client:
    return httpx.Client(timeout=20.0, follow_redirects=False)


def parse_strava_rate_limit_headers(headers: Mapping[str, str]) -> RateLimitInfo:
    """Parse Strava X-ReadRateLimit-* (preferred) or X-RateLimit-* headers."""
    lower = {k.lower(): v for k, v in headers.items()}
    usage_raw = lower.get("x-readratelimit-usage") or lower.get("x-ratelimit-usage")
    limit_raw = lower.get("x-readratelimit-limit") or lower.get("x-ratelimit-limit")
    if not usage_raw or not limit_raw:
        return RateLimitInfo()
    try:
        u_short, u_daily = (int(part.strip()) for part in usage_raw.split(",", 1))
        l_short, l_daily = (int(part.strip()) for part in limit_raw.split(",", 1))
        return RateLimitInfo(
            short_used=u_short,
            short_limit=l_short,
            daily_used=u_daily,
            daily_limit=l_daily,
        )
    except (ValueError, TypeError):
        return RateLimitInfo()


def compute_rate_limit_pause(
    headers: Mapping[str, str],
    status_code: int,
    now: datetime,
) -> tuple[bool, datetime | None, RateLimitInfo]:
    """Return `(should_pause, next_retry_at, rate_limit_info)` for a Strava HTTP response."""
    now_utc = ensure_utc(now)
    rl = parse_strava_rate_limit_headers(headers)

    daily_hit = (
        rl.daily_limit is not None
        and rl.daily_limit > 0
        and rl.daily_used is not None
        and rl.daily_used >= 0.95 * rl.daily_limit
    )
    short_hit = (
        rl.short_limit is not None
        and rl.short_limit > 0
        and rl.short_used is not None
        and rl.short_used >= 0.90 * rl.short_limit
    )

    if daily_hit:
        next_day = (now_utc + timedelta(days=1)).date()
        next_retry = datetime(next_day.year, next_day.month, next_day.day, 0, 1, 0, tzinfo=UTC)
        return True, next_retry, rl

    if status_code == 429 or short_hit:
        next_quarter = ((now_utc.minute // 15) + 1) * 15
        hour_floor = now_utc.replace(minute=0, second=0, microsecond=0)
        next_retry = hour_floor + timedelta(minutes=next_quarter, seconds=5)
        return True, next_retry, rl

    return False, None, rl


def _apply_rate_limit_info(state: VaultSyncState, rl: RateLimitInfo) -> None:
    if rl.short_used is not None:
        state.rate_limit_short_used = rl.short_used
    if rl.short_limit is not None:
        state.rate_limit_short_limit = rl.short_limit
    if rl.daily_used is not None:
        state.rate_limit_daily_used = rl.daily_used
    if rl.daily_limit is not None:
        state.rate_limit_daily_limit = rl.daily_limit


def _strava_vault_request(
    client_factory: Callable[[], httpx.Client],
    settings: Settings,
    method: str,
    path: str,
    **kwargs: Any,
) -> httpx.Response:
    """Execute an SSRF-validated, redirect-disabled Strava HTTP request."""
    base = settings.strava_api_base_url.rstrip("/")
    url = f"{base}{path}"
    validate_outbound_url(
        url,
        allowed_hosts=settings.strava_allowed_hosts,
        resolve_dns=True,
    )
    with client_factory() as client:
        try:
            resp = client.request(method, url, follow_redirects=False, **kwargs)
        except httpx.HTTPError as exc:
            logger.warning("Strava Vault HTTP request failed: %s", type(exc).__name__)
            raise VaultSyncTransientError("Strava upstream request failed") from exc

    if resp.status_code == 408 or 500 <= resp.status_code <= 599:
        raise VaultSyncTransientError(f"Strava upstream HTTP {resp.status_code}")
    if 300 <= resp.status_code < 400:
        raise VaultSyncUpstreamError("Unexpected redirect from Strava upstream")
    return resp


def _get_valid_access_token_unlocked(
    *,
    db: Session,
    conn: OAuthConnection,
    settings: Settings,
    client_factory: Callable[[], httpx.Client],
    now: datetime,
) -> str:
    """Return a valid Strava access token; a refresh holds no row locks across HTTP I/O."""
    try:
        return ensure_valid_strava_access_token(
            db=db,
            conn=conn,
            settings=settings,
            client_factory=client_factory,
            now=now,
        )
    except StravaTransientError as exc:
        raise VaultSyncTransientError(str(exc)) from exc
    except StravaOAuthError as exc:
        raise VaultSyncUpstreamError(str(exc)) from exc
