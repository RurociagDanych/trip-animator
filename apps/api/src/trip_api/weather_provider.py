"""Weather provider interface and the Visual Crossing hourly Timeline adapter."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Protocol

import httpx

if TYPE_CHECKING:
    from trip_api.config import Settings

_KEY_PARAM = re.compile(r"([?&]key=)[^&\s\"']*")


class _RedactKeyFilter(logging.Filter):
    """Mask the `key` query parameter in httpx log records, which print every request URL."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _KEY_PARAM.sub(r"\1REDACTED", str(record.msg))
        if record.args:
            record.args = tuple(
                _KEY_PARAM.sub(r"\1REDACTED", str(arg)) if "key=" in str(arg) else arg
                for arg in (record.args if isinstance(record.args, tuple) else (record.args,))
            )
        return True


# The Visual Crossing key travels in the query string and httpx logs request URLs at INFO.
# A filter keeps the key out of every record whatever level or handlers the host configures.
_httpx_logger = logging.getLogger("httpx")
if not any(isinstance(f, _RedactKeyFilter) for f in _httpx_logger.filters):
    _httpx_logger.addFilter(_RedactKeyFilter())

_TIMELINE_URL = (
    "https://weather.visualcrossing.com/VisualCrossingWebServices/rest/services/timeline"
)
_ELEMENTS = "datetime,datetimeEpoch,temp,conditions,icon,windspeed,winddir,precip"
_TIMEOUT_S = 10.0


class WeatherProviderError(Exception):
    """The provider could not return weather for the requested day."""


class WeatherQuotaError(WeatherProviderError):
    """The provider refused the request because a quota or rate limit is used up."""


@dataclass(frozen=True, slots=True)
class WeatherRecord:
    """One hour of weather in metric units; fields the provider omits are None."""

    temperature_c: float | None
    wind_speed_kmh: float | None
    wind_direction_deg: float | None
    precipitation_mm: float | None
    condition: str | None
    icon: str | None


class WeatherProvider(Protocol):
    """Source of hourly weather; implementations must be called one request at a time.

    `cache_tag` is the provider name plus its method version. Cache rows carry it, and
    the version must change whenever the provider or the way it fetches changes values.
    """

    cache_tag: str

    def fetch_day(self, lat: float, lon: float, day: date) -> dict[datetime, WeatherRecord]:
        """Return the hourly weather at a point for one UTC day, keyed by UTC hour start.

        Raises WeatherQuotaError when a quota or rate limit stops the request and
        WeatherProviderError for any other failure, including an empty answer.
        """
        ...


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


class VisualCrossingProvider:
    """Visual Crossing Timeline API adapter; one request bills 24 records (one UTC day).

    The hourly timeline is used because `include=current` returned midday values 5 to
    8 degrees Celsius below the hourly timeline for historical dates. Visual Crossing
    answers every exhausted limit (rate, concurrency, daily and monthly records)
    with HTTP 429, so only that status is a quota error.
    """

    name = "visualcrossing"
    method_version = "hourly-v1"
    cache_tag = f"{name}-{method_version}"

    def __init__(self, api_key: str, *, client: httpx.Client | None = None) -> None:
        self._api_key = api_key
        self._client = client

    def close(self) -> None:
        """Close the underlying HTTP client if one was created."""
        if self._client is not None:
            self._client.close()
            self._client = None

    def fetch_day(self, lat: float, lon: float, day: date) -> dict[datetime, WeatherRecord]:
        """Fetch the hourly timeline of one UTC day and return its hours by UTC start."""
        url = f"{_TIMELINE_URL}/{lat:.2f},{lon:.2f}/{day.isoformat()}"
        params = {
            "include": "hours",
            "timezone": "Z",
            "unitGroup": "metric",
            "contentType": "json",
            "elements": _ELEMENTS,
            "key": self._api_key,
        }
        failure: str | None = None
        try:
            if self._client is None:
                self._client = httpx.Client(timeout=_TIMEOUT_S)
            response = self._client.get(url, params=params)
        except httpx.HTTPError as exc:
            failure = type(exc).__name__
        if failure is not None:
            # Raised outside the except block so __context__ cannot carry the URL with the key.
            raise WeatherProviderError(f"Weather request failed: {failure}")

        if response.status_code == 429:
            raise WeatherQuotaError("Weather provider quota or rate limit reached")
        if response.status_code != 200:
            raise WeatherProviderError(f"Weather provider returned HTTP {response.status_code}")
        return self._parse(response, day)

    @staticmethod
    def _parse(response: httpx.Response, day: date) -> dict[datetime, WeatherRecord]:
        try:
            payload: Any = response.json()
        except ValueError:
            raise WeatherProviderError("Weather provider returned invalid JSON") from None
        days = payload.get("days") if isinstance(payload, dict) else None
        raw_hours = days[0].get("hours") if isinstance(days, list) and days else None
        if not isinstance(raw_hours, list):
            raise WeatherProviderError("Weather provider response has no hourly records")
        records: dict[datetime, WeatherRecord] = {}
        for item in raw_hours:
            epoch = item.get("datetimeEpoch") if isinstance(item, dict) else None
            if isinstance(epoch, bool) or not isinstance(epoch, int | float):
                continue
            try:
                hour = datetime.fromtimestamp(epoch, UTC).replace(minute=0, second=0, microsecond=0)
            except (ValueError, OverflowError, OSError):
                continue
            if hour.date() != day:
                continue
            records[hour] = WeatherRecord(
                temperature_c=_number(item.get("temp")),
                wind_speed_kmh=_number(item.get("windspeed")),
                wind_direction_deg=_number(item.get("winddir")),
                precipitation_mm=_number(item.get("precip")),
                condition=_text(item.get("conditions")),
                icon=_text(item.get("icon")),
            )
        if not records:
            raise WeatherProviderError("Weather provider response has no hourly records")
        return records


# Readers of the cache have no provider object, so they use the tag of the one provider the
# application builds, and the sync refuses a provider with another tag.
WEATHER_METHOD_TAG = VisualCrossingProvider.cache_tag


def build_weather_provider(settings: Settings) -> WeatherProvider | None:
    """Return the configured provider, or None when no API key is set."""
    key = settings.visual_crossing_api_key.strip()
    if not key:
        return None
    return VisualCrossingProvider(key)
