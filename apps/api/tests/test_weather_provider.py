from __future__ import annotations

import logging
import subprocess
import sys
import traceback
from datetime import UTC, datetime

import httpx
import pytest
from trip_api.weather_provider import (
    VisualCrossingProvider,
    WeatherProviderError,
    WeatherQuotaError,
    build_weather_provider,
)

_KEY = "unit-test-weather-key"

_RECORDED = {
    "queryCost": 1,
    "latitude": 47.05,
    "longitude": 8.3,
    "resolvedAddress": "47.05,8.3",
    "address": "47.05,8.3",
    "timezone": "Etc/UTC",
    "tzoffset": 0.0,
    "currentConditions": {
        "datetime": "10:00:00",
        "datetimeEpoch": 1781863200,
        "temp": 20.0,
        "conditions": "Partially cloudy",
        "icon": "partly-cloudy-day",
        "windspeed": 11.2,
        "winddir": 245.0,
        "precip": 0.0,
    },
}


def _provider(handler: httpx.MockTransport) -> VisualCrossingProvider:
    return VisualCrossingProvider(_KEY, client=httpx.Client(transport=handler))


def _hour() -> datetime:
    return datetime(2026, 6, 19, 10, tzinfo=UTC)


def test_fetches_one_hour_and_reads_current_conditions() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_RECORDED)

    record = _provider(httpx.MockTransport(handler)).fetch_hour(47.05, 8.3, _hour())

    assert record.temperature_c == 20.0
    assert record.condition == "Partially cloudy"
    assert record.icon == "partly-cloudy-day"
    assert record.wind_speed_kmh == 11.2
    assert record.wind_direction_deg == 245.0
    assert record.precipitation_mm == 0.0
    assert len(seen) == 1


def test_request_targets_exact_hour_with_current_only_metric_query() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_RECORDED)

    _provider(httpx.MockTransport(handler)).fetch_hour(-33.85, 151.2, _hour())

    request = seen[0]
    assert request.method == "GET"
    assert request.url.host == "weather.visualcrossing.com"
    assert request.url.path == (
        "/VisualCrossingWebServices/rest/services/timeline/-33.85,151.20/2026-06-19T10:00:00"
    )
    params = dict(request.url.params)
    assert params == {
        "include": "current",
        "timezone": "Z",
        "unitGroup": "metric",
        "contentType": "json",
        "elements": "datetime,temp,conditions,icon,windspeed,winddir,precip",
        "key": _KEY,
    }


def test_missing_optional_values_become_none() -> None:
    body = {"currentConditions": {"datetime": "10:00:00", "temp": 3.5, "precip": None}}

    record = _provider(httpx.MockTransport(lambda r: httpx.Response(200, json=body))).fetch_hour(
        1.0, 2.0, _hour()
    )

    assert record.temperature_c == 3.5
    assert record.precipitation_mm is None
    assert record.condition is None
    assert record.icon is None
    assert record.wind_speed_kmh is None


@pytest.mark.parametrize("body", [{}, {"currentConditions": None}, {"currentConditions": {}}])
def test_response_without_current_conditions_is_a_provider_error(body: dict[str, object]) -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(200, json=body)))

    with pytest.raises(WeatherProviderError) as exc_info:
        provider.fetch_hour(1.0, 2.0, _hour())

    assert not isinstance(exc_info.value, WeatherQuotaError)


def test_http_429_is_a_quota_error() -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(429, text="Too many")))

    with pytest.raises(WeatherQuotaError):
        provider.fetch_hour(1.0, 2.0, _hour())


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, "Bad API Request:The date range exceeded the maximum allowed"),
        (401, "You have exceeded the maximum number of daily result records for your account."),
        (403, "quota"),
        (404, "quota endpoint not found"),
        (500, "Too many open files"),
    ],
)
def test_quota_words_in_a_non_429_body_are_a_provider_error(status: int, body: str) -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(status, text=body)))

    with pytest.raises(WeatherProviderError) as exc_info:
        provider.fetch_hour(1.0, 2.0, _hour())

    assert not isinstance(exc_info.value, WeatherQuotaError)


@pytest.mark.parametrize("status", [400, 401, 404, 500, 503])
def test_other_http_errors_are_provider_errors(status: int) -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(status, text="boom")))

    with pytest.raises(WeatherProviderError) as exc_info:
        provider.fetch_hour(1.0, 2.0, _hour())

    assert not isinstance(exc_info.value, WeatherQuotaError)


def test_invalid_json_is_a_provider_error() -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(200, text="not json")))

    with pytest.raises(WeatherProviderError):
        provider.fetch_hour(1.0, 2.0, _hour())


def test_transport_failure_is_a_provider_error_without_leaking_the_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    provider = _provider(httpx.MockTransport(handler))

    with pytest.raises(WeatherProviderError) as exc_info:
        provider.fetch_hour(1.0, 2.0, _hour())

    assert _KEY not in str(exc_info.value)
    assert _KEY not in repr(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None


def test_http_error_messages_never_contain_the_key() -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(500, text="boom")))

    with pytest.raises(WeatherProviderError) as exc_info:
        provider.fetch_hour(1.0, 2.0, _hour())

    assert _KEY not in str(exc_info.value)
    assert "weather.visualcrossing.com" not in str(exc_info.value)


def test_no_log_record_contains_the_key_even_with_httpx_request_logging_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(200, json=_RECORDED)))

    with caplog.at_level(logging.DEBUG):
        provider.fetch_hour(1.0, 2.0, _hour())

    assert any(r.name == "httpx" for r in caplog.records)
    for record in caplog.records:
        assert _KEY not in record.getMessage()
        assert _KEY not in str(record.args)
    assert _KEY not in caplog.text


def test_failed_requests_leave_the_key_out_of_logs_and_exception_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(500, text="boom")))

    with caplog.at_level(logging.DEBUG), pytest.raises(WeatherProviderError) as exc_info:
        provider.fetch_hour(1.0, 2.0, _hour())

    assert _KEY not in caplog.text
    assert _KEY not in str(exc_info.value)
    assert _KEY not in "".join(traceback.format_exception(exc_info.value))


def test_importing_the_provider_does_not_change_the_httpx_log_level() -> None:
    code = "import logging, trip_api.weather_provider as m;print(logging.getLogger('httpx').level)"
    result = subprocess.run(  # noqa: S603  # fixed argv
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )

    assert result.stdout.strip() == str(logging.NOTSET)


def test_build_provider_returns_none_without_a_key() -> None:
    from trip_api.config import Settings

    assert build_weather_provider(Settings(app_env="test", visual_crossing_api_key="")) is None
    assert build_weather_provider(Settings(app_env="test", visual_crossing_api_key="  ")) is None


def test_build_provider_returns_visual_crossing_with_a_key() -> None:
    from trip_api.config import Settings

    provider = build_weather_provider(Settings(app_env="test", visual_crossing_api_key=_KEY))

    assert isinstance(provider, VisualCrossingProvider)
    assert provider.name == "visualcrossing"
