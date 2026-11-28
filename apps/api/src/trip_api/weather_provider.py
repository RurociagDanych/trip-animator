"""Weather provider interface and the Visual Crossing Timeline adapter."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

import httpx

if TYPE_CHECKING:
    from trip_api.config import Settings

# httpx logs every request URL at INFO and the Visual Crossing key travels in the query string.
logging.getLogger("httpx").setLevel(logging.WARNING)

VISUAL_CROSSING_NAME = "visualcrossing"
_TIMELINE_URL = (
    "https://weather.visualcrossing.com/VisualCrossingWebServices/rest/services/timeline"
)
_ELEMENTS = "datetime,temp,conditions,icon,windspeed,winddir,precip"
_QUOTA_MARKERS = ("exceeded", "quota", "maximum number of", "too many")
_TIMEOUT_S = 20.0


class WeatherProviderError(Exception):
    """The provider could not return weather for the requested hour."""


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
    """Source of hourly weather; implementations must be called one request at a time."""

    name: str

    def fetch_hour(self, lat: float, lon: float, hour: datetime) -> WeatherRecord:
        """Return the weather at a point for one full UTC hour.

        Raises WeatherQuotaError when a quota or rate limit stops the request and
        WeatherProviderError for any other failure.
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
    """Visual Crossing Timeline API adapter; one request bills one record."""

    name = VISUAL_CROSSING_NAME

    def __init__(self, api_key: str, *, client: httpx.Client | None = None) -> None:
        self._api_key = api_key
        self._client = client

    def close(self) -> None:
        """Close the underlying HTTP client if one was created."""
        if self._client is not None:
            self._client.close()
            self._client = None

    def fetch_hour(self, lat: float, lon: float, hour: datetime) -> WeatherRecord:
        """Fetch `currentConditions` of the Timeline API for the exact UTC hour."""
        stamp = hour.astimezone(UTC).strftime("%Y-%m-%dT%H:00:00")
        url = f"{_TIMELINE_URL}/{lat:.2f},{lon:.2f}/{stamp}"
        params = {
            "include": "current",
            "timezone": "Z",
            "unitGroup": "metric",
            "contentType": "json",
            "elements": _ELEMENTS,
            "key": self._api_key,
        }
        try:
            if self._client is None:
                self._client = httpx.Client(timeout=_TIMEOUT_S)
            response = self._client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise WeatherProviderError(f"Weather request failed: {type(exc).__name__}") from None

        if response.status_code == 429 or self._is_quota_message(response):
            raise WeatherQuotaError("Weather provider quota or rate limit reached")
        if response.status_code != 200:
            raise WeatherProviderError(f"Weather provider returned HTTP {response.status_code}")
        return self._parse(response)

    @staticmethod
    def _is_quota_message(response: httpx.Response) -> bool:
        if response.status_code < 400:
            return False
        body = response.text[:2000].lower()
        return any(marker in body for marker in _QUOTA_MARKERS)

    @staticmethod
    def _parse(response: httpx.Response) -> WeatherRecord:
        try:
            payload: Any = response.json()
        except ValueError:
            raise WeatherProviderError("Weather provider returned invalid JSON") from None
        current = payload.get("currentConditions") if isinstance(payload, dict) else None
        if not isinstance(current, dict) or not current:
            raise WeatherProviderError("Weather provider response has no current conditions")
        return WeatherRecord(
            temperature_c=_number(current.get("temp")),
            wind_speed_kmh=_number(current.get("windspeed")),
            wind_direction_deg=_number(current.get("winddir")),
            precipitation_mm=_number(current.get("precip")),
            condition=_text(current.get("conditions")),
            icon=_text(current.get("icon")),
        )


def build_weather_provider(settings: Settings) -> WeatherProvider | None:
    """Return the configured provider, or None when no API key is set."""
    key = settings.visual_crossing_api_key.strip()
    if not key:
        return None
    return VisualCrossingProvider(key)
