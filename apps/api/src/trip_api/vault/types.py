"""Vault sync constants, exceptions and result dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from trip_api.db import (
    VaultActivity,
)
from trip_api.deps import ensure_utc

VAULT_SYNC_PAGE_SIZE = 200
VAULT_SYNC_LEASE_SECONDS = 180
VAULT_SYNC_MAX_RETRIES = 5
VAULT_SYNC_INLINE_INCREMENTAL_MAX_PAGES = 2
VAULT_SYNC_STAGE_POLYLINE_MAX_POINTS = 300
VAULT_EXPLORER_ZOOM = 14

_INDOOR_VIRTUAL_SPORT_TYPES: frozenset[str] = frozenset(
    {
        "virtualride",
        "virtualrun",
        "virtualrow",
        "weighttraining",
        "workout",
        "yoga",
        "crossfit",
        "elliptical",
        "stairstepper",
        "pilates",
        "hiit",
        "tabletennis",
        "badminton",
        "squash",
        "racquetball",
    }
)


class VaultSyncUpstreamError(RuntimeError):
    """Raised when Strava returns an unexpected error or redirect during Vault sync."""


class VaultSyncTransientError(VaultSyncUpstreamError):
    """A provider or transport failure eligible for bounded durable retries."""


@dataclass(frozen=True, slots=True)
class ManualSyncBudgetSnapshot:
    """Current rolling-window manual Strava sync budget for a user."""

    limit: int
    remaining: int
    reset_at: datetime | None
    retry_after_seconds: int | None


class FullBackfillNotNeededError(Exception):
    """Raised when a manual full re-scan is requested but Strava history is already complete."""

    def __init__(self) -> None:
        super().__init__(
            "Strava history is already complete; incremental sync and webhooks keep it current."
        )


class ManualSyncBudgetExceededError(RuntimeError):
    """Raised when a user exhausts the rolling manual Strava sync budget."""

    def __init__(
        self,
        *,
        limit: int,
        window_seconds: int,
        reset_at: datetime,
        retry_after_seconds: int,
    ) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self.reset_at = ensure_utc(reset_at)
        self.retry_after_seconds = retry_after_seconds
        if window_seconds == 3600:
            window_label = "hour"
        elif window_seconds % 60 == 0:
            window_label = f"{window_seconds // 60} minutes"
        else:
            window_label = f"{window_seconds} seconds"
        super().__init__(
            f"Manual Strava sync limit reached ({limit} per {window_label}). "
            f"Try again after {self.reset_at.strftime('%Y-%m-%dT%H:%M:%SZ')}."
        )


@dataclass(frozen=True, slots=True)
class RateLimitInfo:
    short_used: int | None = None
    short_limit: int | None = None
    daily_used: int | None = None
    daily_limit: int | None = None


@dataclass(frozen=True, slots=True)
class PreparedStageVaultGeometry:
    """Pure CPU-computed polyline, Z14 tiles, bounds, and telemetry stats for a Stage."""

    summary_polyline: str | None
    tiles_z14: frozenset[tuple[int, int]]
    start_lat: float | None = None
    start_lon: float | None = None
    end_lat: float | None = None
    end_lon: float | None = None
    min_lat: float | None = None
    max_lat: float | None = None
    min_lon: float | None = None
    max_lon: float | None = None
    elev_high_m: float | None = None
    elev_low_m: float | None = None
    avg_hr_bpm: float | None = None
    max_hr_bpm: float | None = None
    avg_watts: float | None = None


@dataclass(frozen=True, slots=True)
class UpsertActivityResult:
    vault_activity: VaultActivity
    created: bool
    has_gps: bool
    tiles_computed: bool
