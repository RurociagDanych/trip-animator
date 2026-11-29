from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from trip_api.weather_plan import (
    MAX_HOURS_PER_STAGE,
    TrackSample,
    sample_hours,
    weather_cell,
)


def _t(hour: int, minute: int = 0, second: int = 0, day: int = 1) -> datetime:
    return datetime(2026, 6, day, hour, minute, second, tzinfo=UTC)


def test_samples_every_full_hour_from_hour_before_first_to_hour_after_last() -> None:
    points = [
        TrackSample(_t(8, 20), 47.0, 8.0),
        TrackSample(_t(10, 40), 47.1, 8.1),
    ]

    samples = sample_hours(points)

    assert [s.hour for s in samples] == [_t(8), _t(9), _t(10), _t(11)]


def test_points_exactly_on_an_hour_do_not_add_extra_hours() -> None:
    points = [TrackSample(_t(8), 47.0, 8.0), TrackSample(_t(10), 47.1, 8.1)]

    assert [s.hour for s in sample_hours(points)] == [_t(8), _t(9), _t(10)]


def test_position_is_the_point_closest_in_time_to_the_hour() -> None:
    points = [
        TrackSample(_t(8, 50), 47.00, 8.00),
        TrackSample(_t(9, 5), 47.20, 8.20),
        TrackSample(_t(9, 40), 47.40, 8.40),
        TrackSample(_t(10, 5), 47.60, 8.60),
    ]

    by_hour = {s.hour: (s.lat_cell, s.lon_cell) for s in sample_hours(points)}

    assert by_hour[_t(9)] == (47.25, 8.25)
    assert by_hour[_t(10)] == (47.5, 8.5)


def test_hours_outside_the_track_clamp_to_the_first_and_last_point() -> None:
    points = [TrackSample(_t(8, 30), 47.0, 8.0), TrackSample(_t(9, 30), 48.0, 9.0)]

    by_hour = {s.hour: (s.lat_cell, s.lon_cell) for s in sample_hours(points)}

    assert by_hour[_t(8)] == (47.0, 8.0)
    assert by_hour[_t(10)] == (48.0, 9.0)


def test_single_point_gives_the_hour_before_and_after() -> None:
    samples = sample_hours([TrackSample(_t(8, 30), 47.0, 8.0)])

    assert [s.hour for s in samples] == [_t(8), _t(9)]


def test_positions_are_rounded_to_cache_cells() -> None:
    samples = sample_hours([TrackSample(_t(8), 47.0512, 8.2987)])

    assert (samples[0].lat_cell, samples[0].lon_cell) == (47.0, 8.25)


def test_unsorted_points_are_ordered_by_time_first() -> None:
    points = [TrackSample(_t(10), 48.0, 9.0), TrackSample(_t(8), 47.0, 8.0)]

    samples = sample_hours(points)

    assert [s.hour for s in samples] == [_t(8), _t(9), _t(10)]
    assert (samples[0].lat_cell, samples[0].lon_cell) == (47.0, 8.0)


def test_empty_track_has_no_samples() -> None:
    assert sample_hours([]) == []


def test_stage_longer_than_the_hour_cap_is_not_sampled() -> None:
    start = _t(0)
    points = [
        TrackSample(start, 47.0, 8.0),
        TrackSample(start + timedelta(hours=MAX_HOURS_PER_STAGE + 2), 47.0, 8.0),
    ]

    with pytest.raises(ValueError, match="hours"):
        sample_hours(points)


@pytest.mark.parametrize(
    ("lat", "lon", "cell"),
    [
        (0.125, -0.125, (0.0, 0.0)),
        (0.375, -0.375, (0.5, -0.5)),
        (47.0249, 8.1251, (47.0, 8.25)),
        (-33.85, 151.2, (-33.75, 151.25)),
    ],
)
def test_cell_rounding_is_symmetric_around_zero_and_never_negative_zero(
    lat: float, lon: float, cell: tuple[float, float]
) -> None:
    assert weather_cell(lat, lon) == cell
    assert str(weather_cell(lat, lon)[0]) == str(cell[0])
    assert str(weather_cell(lat, lon)[1]) == str(cell[1])
