from __future__ import annotations

import logging
import subprocess
import sys
import traceback
from datetime import UTC, date, datetime

import httpx
import pytest
from trip_api.weather_provider import (
    VisualCrossingProvider,
    WeatherProviderError,
    WeatherQuotaError,
    build_weather_provider,
)

_KEY = "unit-test-weather-key"

_DAY = date(2026, 8, 15)
_DAY_START = int(datetime(2026, 8, 15, tzinfo=UTC).timestamp())
_TEMPS = [
    14.1, 13.6, 13.2, 12.9, 12.8, 13.4, 15.2, 17.6, 20.1, 22.8, 25.0, 27.0,
    28.4, 29.1, 29.3, 28.7, 27.5, 25.6, 23.0, 20.8, 19.1, 17.8, 16.6, 15.7,
]  # fmt: skip


def _hourly_body(*, hours: int = 24) -> dict[str, object]:
    return {
        "queryCost": 24,
        "latitude": 49.5,
        "longitude": 20.5,
        "resolvedAddress": "49.5,20.5",
        "address": "49.5,20.5",
        "timezone": "Etc/UTC",
        "tzoffset": 0.0,
        "days": [
            {
                "datetime": "2026-08-15",
                "datetimeEpoch": _DAY_START,
                "hours": [
                    {
                        "datetime": f"{h:02d}:00:00",
                        "datetimeEpoch": _DAY_START + h * 3600,
                        "temp": _TEMPS[h],
                        "conditions": "Partially cloudy" if h % 2 else "Clear",
                        "icon": "partly-cloudy-day" if h % 2 else "clear-day",
                        "windspeed": 10.0 + h / 10,
                        "winddir": 200.0 + h,
                        "precip": 0.0,
                    }
                    for h in range(hours)
                ],
            }
        ],
    }


_RECORDED = _hourly_body()


def _provider(handler: httpx.MockTransport) -> VisualCrossingProvider:
    return VisualCrossingProvider(_KEY, client=httpx.Client(transport=handler))


def _day() -> date:
    return _DAY


def _hour_utc(hour: int) -> datetime:
    return datetime(2026, 8, 15, hour, tzinfo=UTC)


def test_fetches_one_utc_day_and_parses_24_hourly_records() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_RECORDED)

    records = _provider(httpx.MockTransport(handler)).fetch_day(49.5, 20.5, _day())

    assert len(seen) == 1
    assert list(records) == [_hour_utc(h) for h in range(24)]
    noon = records[_hour_utc(11)]
    assert noon.temperature_c == 27.0
    assert noon.condition == "Partially cloudy"
    assert noon.icon == "partly-cloudy-day"
    assert noon.wind_speed_kmh == 11.1
    assert noon.wind_direction_deg == 211.0
    assert noon.precipitation_mm == 0.0


def test_request_asks_for_the_hourly_timeline_of_one_utc_day() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_RECORDED)

    _provider(httpx.MockTransport(handler)).fetch_day(-33.75, 151.25, _day())

    request = seen[0]
    assert request.method == "GET"
    assert request.url.host == "weather.visualcrossing.com"
    assert request.url.path == (
        "/VisualCrossingWebServices/rest/services/timeline/-33.75,151.25/2026-08-15"
    )
    assert dict(request.url.params) == {
        "include": "hours",
        "timezone": "Z",
        "unitGroup": "metric",
        "contentType": "json",
        "elements": "datetime,datetimeEpoch,temp,conditions,icon,windspeed,winddir,precip",
        "key": _KEY,
    }


def test_missing_optional_values_become_none() -> None:
    body = {
        "days": [
            {"hours": [{"datetimeEpoch": _DAY_START + 10 * 3600, "temp": 3.5, "precip": None}]}
        ]
    }

    records = _provider(httpx.MockTransport(lambda r: httpx.Response(200, json=body))).fetch_day(
        1.0, 2.0, _day()
    )

    record = records[_hour_utc(10)]
    assert record.temperature_c == 3.5
    assert record.precipitation_mm is None
    assert record.condition is None
    assert record.icon is None
    assert record.wind_speed_kmh is None


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"days": None},
        {"days": []},
        {"days": [{}]},
        {"days": [{"hours": []}]},
        {"days": [{"hours": [{"temp": 3.0}]}]},
    ],
)
def test_response_without_hourly_records_is_a_provider_error(body: dict[str, object]) -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(200, json=body)))

    with pytest.raises(WeatherProviderError) as exc_info:
        provider.fetch_day(1.0, 2.0, _day())

    assert not isinstance(exc_info.value, WeatherQuotaError)


def test_hours_outside_the_requested_day_are_ignored() -> None:
    body = _hourly_body(hours=24)
    day = body["days"][0]  # type: ignore[index]
    day["hours"].append({"datetimeEpoch": _DAY_START + 24 * 3600, "temp": 1.0})

    records = _provider(httpx.MockTransport(lambda r: httpx.Response(200, json=body))).fetch_day(
        1.0, 2.0, _day()
    )

    assert len(records) == 24
    assert datetime(2026, 8, 16, tzinfo=UTC) not in records


def test_http_429_is_a_quota_error() -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(429, text="Too many")))

    with pytest.raises(WeatherQuotaError):
        provider.fetch_day(1.0, 2.0, _day())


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
        provider.fetch_day(1.0, 2.0, _day())

    assert not isinstance(exc_info.value, WeatherQuotaError)


@pytest.mark.parametrize("status", [400, 401, 404, 500, 503])
def test_other_http_errors_are_provider_errors(status: int) -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(status, text="boom")))

    with pytest.raises(WeatherProviderError) as exc_info:
        provider.fetch_day(1.0, 2.0, _day())

    assert not isinstance(exc_info.value, WeatherQuotaError)


def test_invalid_json_is_a_provider_error() -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(200, text="not json")))

    with pytest.raises(WeatherProviderError):
        provider.fetch_day(1.0, 2.0, _day())


def test_transport_failure_is_a_provider_error_without_leaking_the_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    provider = _provider(httpx.MockTransport(handler))

    with pytest.raises(WeatherProviderError) as exc_info:
        provider.fetch_day(1.0, 2.0, _day())

    assert _KEY not in str(exc_info.value)
    assert _KEY not in repr(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None


def test_http_error_messages_never_contain_the_key() -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(500, text="boom")))

    with pytest.raises(WeatherProviderError) as exc_info:
        provider.fetch_day(1.0, 2.0, _day())

    assert _KEY not in str(exc_info.value)
    assert "weather.visualcrossing.com" not in str(exc_info.value)


def test_no_log_record_contains_the_key_even_with_httpx_request_logging_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(200, json=_RECORDED)))

    with caplog.at_level(logging.DEBUG):
        provider.fetch_day(1.0, 2.0, _day())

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
        provider.fetch_day(1.0, 2.0, _day())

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
    assert provider.cache_tag == f"{provider.name}-{provider.method_version}"
    assert provider.cache_tag == "visualcrossing-hourly-v1"


def _epoch_body(*items: object) -> dict[str, object]:
    return {"days": [{"hours": list(items)}]}


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "1e20", "99999999999999"])
def test_an_invalid_epoch_is_skipped_like_a_missing_one(raw: str) -> None:
    text = (
        f'{{"days":[{{"hours":[{{"datetimeEpoch": {raw}, "temp": 1}},'
        f' {{"datetimeEpoch": {_DAY_START + 10 * 3600}, "temp": 2}}]}}]}}'
    )
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(200, text=text)))

    records = provider.fetch_day(1.0, 2.0, _day())

    assert list(records) == [_hour_utc(10)]
    assert records[_hour_utc(10)].temperature_c == 2.0


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "1e20", "99999999999999"])
def test_a_response_with_only_invalid_epochs_is_a_provider_error(raw: str) -> None:
    text = f'{{"days":[{{"hours":[{{"datetimeEpoch": {raw}, "temp": 1}}]}}]}}'
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(200, text=text)))

    with pytest.raises(WeatherProviderError):
        provider.fetch_day(1.0, 2.0, _day())


def test_an_epoch_inside_an_hour_is_truncated_to_the_hour_start() -> None:
    body = _epoch_body({"datetimeEpoch": _DAY_START + 10 * 3600 + 25 * 60 + 30, "temp": 4.0})
    provider = _provider(httpx.MockTransport(lambda r: httpx.Response(200, json=body)))

    assert list(provider.fetch_day(1.0, 2.0, _day())) == [_hour_utc(10)]
