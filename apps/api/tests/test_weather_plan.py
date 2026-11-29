from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest
from trip_api.weather_plan import read_track_points, stage_fingerprint

_T0 = datetime(2026, 6, 19, 8, 0, tzinfo=UTC)


def _write_silver(
    path: Path, rows: list[tuple[int, datetime | None, float, float, bool]], *, trimmed: bool = True
) -> Path:
    con = duckdb.connect(":memory:")
    try:
        columns = "seq BIGINT, ts_utc TIMESTAMPTZ, lat DOUBLE, lon DOUBLE" + (
            ", is_trimmed BOOLEAN" if trimmed else ""
        )
        con.execute(f"CREATE TABLE t ({columns})")  # noqa: S608
        for seq, ts, lat, lon, is_trimmed in rows:
            values = (seq, ts, lat, lon, is_trimmed) if trimmed else (seq, ts, lat, lon)
            marks = ", ".join("?" for _ in values)
            con.execute(f"INSERT INTO t VALUES ({marks})", list(values))  # noqa: S608
        con.execute(f"COPY t TO '{path}' (FORMAT PARQUET)")  # noqa: S608
    finally:
        con.close()
    return path


def _line(count: int) -> list[tuple[int, datetime | None, float, float, bool]]:
    return [
        (i, _T0 + timedelta(minutes=10 * i), 47.0 + 0.001 * i, 8.0, False) for i in range(count)
    ]


def test_every_raw_point_is_returned_without_downsampling(tmp_path: Path) -> None:
    path = _write_silver(tmp_path / "s.parquet", _line(15_000))

    points = read_track_points(path, trim_start_s=None, trim_end_s=None)

    assert len(points) == 15_000
    assert points[0].ts == _T0
    assert points[1].ts == _T0 + timedelta(minutes=10)
    assert (points[1].lat, points[1].lon) == (47.001, 8.0)


def test_points_flagged_as_trimmed_and_without_time_are_left_out(tmp_path: Path) -> None:
    rows = _line(4)
    rows[0] = (0, rows[0][1], 47.0, 8.0, True)
    rows[2] = (2, None, 47.002, 8.0, False)
    path = _write_silver(tmp_path / "s.parquet", rows)

    points = read_track_points(path, trim_start_s=None, trim_end_s=None)

    assert [p.lat for p in points] == [47.001, 47.003]


def test_trims_are_seconds_after_the_first_timestamp(tmp_path: Path) -> None:
    path = _write_silver(tmp_path / "s.parquet", _line(12))

    points = read_track_points(path, trim_start_s=1200.0, trim_end_s=3000.0)

    assert [p.ts for p in points] == [_T0 + timedelta(minutes=m) for m in (20, 30, 40, 50)]


def test_a_trim_window_without_points_gives_an_empty_list(tmp_path: Path) -> None:
    path = _write_silver(tmp_path / "s.parquet", _line(3))

    assert read_track_points(path, trim_start_s=7200.0, trim_end_s=None) == []


def test_files_without_the_trim_flag_column_are_read(tmp_path: Path) -> None:
    path = _write_silver(tmp_path / "s.parquet", _line(3), trimmed=False)

    assert len(read_track_points(path, trim_start_s=None, trim_end_s=None)) == 3


def _stage(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "silver_object_key": "silver/a.parquet",
        "etl_version": 3,
        "trim_start_s": None,
        "trim_end_s": None,
        "has_timestamps": True,
        "min_lat": 47.0,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_fingerprint_is_stable_for_the_same_stage_inputs() -> None:
    assert stage_fingerprint(_stage()) == stage_fingerprint(_stage())  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "change",
    [
        {"silver_object_key": "silver/b.parquet"},
        {"etl_version": 4},
        {"trim_start_s": 60.0},
        {"trim_end_s": 60.0},
        {"has_timestamps": False},
    ],
)
def test_fingerprint_changes_with_each_input_that_decides_the_samples(
    change: dict[str, object],
) -> None:
    assert stage_fingerprint(_stage(**change)) != stage_fingerprint(_stage())  # type: ignore[arg-type]


def test_fingerprint_changes_with_the_cell_size(monkeypatch: pytest.MonkeyPatch) -> None:
    import trip_api.weather_plan as weather_plan

    before = stage_fingerprint(_stage())  # type: ignore[arg-type]
    monkeypatch.setattr(weather_plan, "CELL_DEGREES", 0.5)

    assert stage_fingerprint(_stage()) != before  # type: ignore[arg-type]


def test_fingerprint_ignores_the_stored_bounding_box() -> None:
    assert stage_fingerprint(_stage(min_lat=None)) == stage_fingerprint(_stage())  # type: ignore[arg-type]


def test_fingerprint_of_a_stage_with_a_bounding_box_is_pinned_to_the_current_formula() -> None:
    assert (
        stage_fingerprint(_stage())  # type: ignore[arg-type]
        == "5d9683bbbd5484b056f17bfd39f40c23085faee16eb756fbd068664e21cf585a"
    )


def test_stage_with_timestamps_but_no_coordinates_is_skipped_as_no_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import contextlib

    import trip_api.weather_plan as weather_plan

    monkeypatch.setattr(
        weather_plan, "materialize_silver_parquet", lambda store, stage: contextlib.nullcontext("x")
    )
    monkeypatch.setattr(weather_plan, "read_track_points", lambda path, **kwargs: [])

    plan = weather_plan.plan_stage(None, _stage())  # type: ignore[arg-type]

    assert (plan.samples, plan.skip_reason) == ([], "no_data")


def test_plan_stored_with_the_old_rule_for_a_stage_without_a_bounding_box_goes_stale() -> None:
    assert (
        stage_fingerprint(_stage(min_lat=None))  # type: ignore[arg-type]
        != "e2a8d7e69195e21206da77732d194a8b2f3b4ebecf98845316a972772f68ac90"
    )
