"""Pure parsers for Strava payload fields, filter dates and timestamps."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from trip_api.deps import ensure_utc


def _opt_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        fval = float(value)
        return fval if math.isfinite(fval) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            fval = float(text)
            return fval if math.isfinite(fval) else None
        except ValueError:
            return None
    return None


def _opt_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return int(float(text))
        except ValueError:
            return None
    return None


def _opt_str(value: object, max_len: int | None = None) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    return cleaned[:max_len] if max_len is not None else cleaned


def _parse_latlng_pair(raw: object) -> tuple[float, float] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return None
    lat = _opt_float(raw[0])
    lon = _opt_float(raw[1])
    if lat is None or lon is None:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return (lat, lon)


def parse_filter_epoch(raw_value: str, *, end_of_day: bool) -> int:
    """Parse YYYY-MM-DD, ISO-8601 timestamp, or UNIX epoch seconds into non-negative epoch."""
    cleaned = raw_value.strip()
    if not cleaned:
        raise ValueError("Empty date filter value")
    if cleaned.isascii() and cleaned.isdigit():
        epoch = int(cleaned)
    elif len(cleaned) == 10:
        parsed_date = date.fromisoformat(cleaned)
        boundary = time(23, 59, 59, tzinfo=UTC) if end_of_day else time(0, 0, 0, tzinfo=UTC)
        epoch = int(datetime.combine(parsed_date, boundary).timestamp())
    else:
        normalized = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        epoch = int(dt.astimezone(UTC).timestamp())
    if epoch < 0:
        raise ValueError("Date filter timestamp must be non-negative")
    return epoch


def parse_strava_timestamps(
    item: Mapping[str, Any],
    *,
    fallback_now: datetime,
) -> tuple[datetime, datetime | None, date, str | None, int]:
    """Parse Strava UTC start_date and fake-Z start_date_local into exact temporal columns."""
    started_at: datetime | None = None
    raw_utc = _opt_str(item.get("start_date"))
    if raw_utc:
        try:
            normalized = raw_utc[:-1] + "+00:00" if raw_utc.endswith("Z") else raw_utc
            started_at = ensure_utc(datetime.fromisoformat(normalized))
        except ValueError:
            started_at = None
    if started_at is None:
        started_at = ensure_utc(fallback_now)

    started_at_local: datetime | None = None
    raw_local = _opt_str(item.get("start_date_local"))
    if raw_local:
        cleaned_local = raw_local[:-1] if raw_local.endswith("Z") else raw_local
        try:
            started_at_local = datetime.fromisoformat(cleaned_local).replace(tzinfo=None)
        except ValueError:
            started_at_local = None

    utc_offset_s = _opt_int(item.get("utc_offset")) or 0
    if started_at_local is None and utc_offset_s != 0:
        started_at_local = (started_at + timedelta(seconds=utc_offset_s)).replace(tzinfo=None)

    local_date = started_at_local.date() if started_at_local is not None else started_at.date()
    timezone_name = _opt_str(item.get("timezone"), 64)
    return started_at, started_at_local, local_date, timezone_name, utc_offset_s
