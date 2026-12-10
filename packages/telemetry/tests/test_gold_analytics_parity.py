"""Parity of the Gold dbt marts with the canonical Python analytics on shared fixture tracks."""

from __future__ import annotations

import json
import math
import random
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import polars as pl
import pytest
from trip_telemetry import extract_stage_highlights, run_dbt_gold_build, write_silver_parquet
from trip_telemetry.analytics import _suggest_dwell_icon
from trip_telemetry.schemas import ClimbHighlight, DwellStop

M_PER_DEG_LAT = 111_194.9
T0 = datetime(2024, 7, 1, 8, 0, 0, tzinfo=UTC)
NAN = float("nan")
_UNSET: Any = object()


@dataclass
class Pt:
    """One Silver point; `grade=_UNSET` derives the grade from the step."""

    dist: float
    elev: float | None
    grade: Any = _UNSET
    seg: int = 0
    ts_s: float | None = 0.0
    north_m: float = 0.0
    east_m: float = 0.0
    speed: float = 2.5
    moving: bool = True
    hr: int | None = None
    watts: int | None = None
    cadence: int | None = None


@dataclass
class Stage:
    stage_id: str
    points: list[Pt]
    lat0: float = 10.0
    lon0: float = 0.0
    t0: datetime = T0
    trip_id: str = "trip-parity"
    nan_encoding: bool = False
    notes: dict[str, Any] = field(default_factory=dict)


def _grade(points: Sequence[Pt], i: int) -> float | None:
    p = points[i]
    if p.grade is not _UNSET:
        return None if p.grade is None else float(p.grade)
    if i == 0 or p.elev is None or points[i - 1].elev is None:
        return 0.0
    step = p.dist - points[i - 1].dist
    return (p.elev - points[i - 1].elev) / step * 100.0 if step >= 1.0 else 0.0


def _stage_frame(stage: Stage) -> pl.DataFrame:
    pts = stage.points

    def missing(value: float | None) -> float | None:
        return NAN if stage.nan_encoding and value is None else value

    m_per_deg_lon = M_PER_DEG_LAT * math.cos(math.radians(stage.lat0))
    rows: list[dict[str, Any]] = []
    for i, p in enumerate(pts):
        rows.append(
            {
                "trip_id": stage.trip_id,
                "stage_id": stage.stage_id,
                "seq": i,
                "ts_utc": None if p.ts_s is None else stage.t0 + timedelta(seconds=p.ts_s),
                "lat": stage.lat0 + (p.dist + p.north_m) / M_PER_DEG_LAT,
                "lon": stage.lon0 + p.east_m / m_per_deg_lon,
                "elev_raw_m": missing(p.elev),
                "elev_m": missing(p.elev),
                "delta_dist_m": 0.0 if i == 0 else p.dist - pts[i - 1].dist,
                "cum_dist_m": p.dist,
                "speed_mps": p.speed,
                "grade_pct": missing(_grade(pts, i)),
                "hr_bpm": p.hr,
                "cadence": p.cadence,
                "watts": p.watts,
                "segment_idx": p.seg,
                "is_moving": p.moving,
                "is_trimmed": False,
            }
        )
    return pl.DataFrame(
        rows,
        schema={
            "trip_id": pl.Utf8,
            "stage_id": pl.Utf8,
            "seq": pl.Int64,
            "ts_utc": pl.Datetime("us", "UTC"),
            "lat": pl.Float64,
            "lon": pl.Float64,
            "elev_raw_m": pl.Float64,
            "elev_m": pl.Float64,
            "delta_dist_m": pl.Float64,
            "cum_dist_m": pl.Float64,
            "speed_mps": pl.Float64,
            "grade_pct": pl.Float64,
            "hr_bpm": pl.Int32,
            "cadence": pl.Int32,
            "watts": pl.Int32,
            "segment_idx": pl.Int32,
            "is_moving": pl.Boolean,
            "is_trimmed": pl.Boolean,
        },
    )


def _write(stages: Sequence[Stage], silver_dir: Path) -> dict[str, Path]:
    return {
        s.stage_id: write_silver_parquet(_stage_frame(s), silver_dir / f"{s.stage_id}.parquet")
        for s in stages
    }


def _walk(
    points: list[Pt],
    steps: int,
    *,
    rise: float,
    step_m: float = 25.0,
    grade: Any = _UNSET,
    seg: int = 0,
    dt: float = 10.0,
) -> None:
    """Append `steps` points continuing the last point by `step_m` and `rise` metres."""
    for _ in range(steps):
        last = points[-1]
        assert last.ts_s is not None and last.elev is not None
        points.append(
            Pt(
                last.dist + step_m,
                last.elev + rise,
                grade=grade,
                seg=seg,
                ts_s=last.ts_s + dt,
                speed=step_m / dt,
            )
        )


def _start(elev: float | None = 1000.0, seg: int = 0) -> list[Pt]:
    return [Pt(0.0, elev, seg=seg, ts_s=0.0)]


def _missing_value_variants(stage_id: str, pts: list[Pt]) -> list[Stage]:
    return [
        Stage(f"{stage_id}-nan", pts, nan_encoding=True),
        Stage(f"{stage_id}-null", pts),
    ]


def _climb_stages() -> list[Stage]:
    stages: list[Stage] = []

    pts = _start()
    _walk(pts, 40, rise=1.5)
    _walk(pts, 12, rise=-1.25)
    _walk(pts, 40, rise=1.5)
    stages.append(Stage("climb-bridged-dip", pts))

    pts = _start()
    _walk(pts, 30, rise=1.5)
    _walk(pts, 14, rise=0.0)
    _walk(pts, 30, rise=1.5)
    stages.append(Stage("climb-long-dip", pts))

    pts = _start()
    _walk(pts, 30, rise=1.5)
    _walk(pts, 4, rise=-5.0, step_m=25.0)
    _walk(pts, 30, rise=1.5)
    stages.append(Stage("climb-deep-dip", pts))

    pts = _start()
    _walk(pts, 40, rise=1.5)
    for idx in (10, 11):
        pts[idx].elev = None
        pts[idx].grade = None
    pts[25].elev = None
    pts[25].grade = None
    stages += _missing_value_variants("climb-null-elevation", pts)

    pts = _start()
    _walk(pts, 30, rise=1.5)
    _walk(pts, 8, rise=0.0)
    pts[36].elev = None
    pts[36].grade = None
    _walk(pts, 30, rise=1.5)
    stages += _missing_value_variants("climb-null-elevation-in-dip", pts)

    pts = _start()
    _walk(pts, 40, rise=1.2, grade=None)
    _walk(pts, 1, rise=0.4, step_m=0.5, grade=None)
    _walk(pts, 10, rise=1.2, grade=None)
    stages += _missing_value_variants("climb-null-grade", pts)

    pts = _start()
    _walk(pts, 60, rise=0.65, grade=2.6)
    stages.append(Stage("climb-gentle-grade", pts))

    pts = _start()
    _walk(pts, 30, rise=1.5, seg=0)
    pts.append(Pt(pts[-1].dist + 25.0, 1000.0, seg=1, ts_s=400.0))
    _walk(pts, 30, rise=1.5, seg=1)
    stages.append(Stage("climb-segment-break", pts))

    pts = _start()
    _walk(pts, 8, rise=0.0)
    stages.append(Stage("climb-none", pts))
    return stages


def _stationary(
    count: int,
    *,
    start_s: float,
    every_s: float = 15.0,
    north_m: float = 0.0,
    east_m: float = 0.0,
    seg: int = 0,
    moving: bool = False,
    speed: float = 0.0,
    jitter_m: float = 0.0,
) -> list[Pt]:
    return [
        Pt(
            0.0,
            None,
            seg=seg,
            ts_s=start_s + i * every_s,
            north_m=north_m + (jitter_m if i % 2 else 0.0),
            east_m=east_m,
            speed=speed,
            moving=moving,
        )
        for i in range(count)
    ]


def _dwell_stages() -> list[Stage]:
    stages: list[Stage] = []

    pts: list[Pt] = [Pt(0.0, None, ts_s=i * 10.0, north_m=i * 30.0) for i in range(6)]
    cluster = _stationary(20, start_s=100.0, north_m=200.0, jitter_m=5.0)
    for p in cluster[10:]:
        p.seg = 1
    pts += cluster
    pts.append(Pt(0.0, None, seg=1, ts_s=None, north_m=200.0, speed=0.0, moving=False))
    pts += _stationary(14, start_s=600.0, north_m=200.0, seg=1)
    pts += [Pt(0.0, None, seg=1, ts_s=800.0 + i * 10.0, north_m=300.0 + i * 30.0) for i in range(4)]
    stages.append(Stage("dwell-stationary-cluster", pts))

    pts = [
        Pt(0.0, None, ts_s=i * 20.0, north_m=i * 1.1, speed=0.05, moving=True) for i in range(100)
    ]
    stages.append(Stage("dwell-slow-walker", pts))

    pts = [Pt(0.0, None, ts_s=i * 20.0, north_m=0.0, speed=0.3, moving=True) for i in range(20)] + [
        Pt(0.0, None, ts_s=400.0 + i * 20.0, north_m=0.0, speed=NAN, moving=True) for i in range(20)
    ]
    stages.append(Stage("dwell-slow-then-nan-speed", pts))

    for name, lon, start_utc, expected in MEAL_CASES:
        pts = _stationary(100, start_s=0.0, every_s=20.0)
        h, m = (int(x) for x in start_utc.split(":"))
        stages.append(
            Stage(
                f"dwell-{name}",
                pts,
                lat0=10.0,
                lon0=lon,
                t0=datetime(2024, 7, 1, h, m, tzinfo=UTC),
                notes={"expected_icon": expected},
            )
        )
    return stages


MEAL_CASES = [
    ("meal-east-boundary", 7.5, "10:10", "meal"),
    ("meal-east-below-boundary", 7.4999, "10:10", "coffee"),
    ("meal-west-boundary", -7.5, "15:05", "meal"),
    ("meal-west-below-boundary", -7.4999, "15:05", "coffee"),
    ("meal-far-east-wraps", 172.0, "08:30", "meal"),
    ("meal-far-west-wraps", -172.0, "05:30", "meal"),
]


def _dbt_rows(db: Path, sql: str) -> list[tuple[Any, ...]]:
    con = duckdb.connect(str(db), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _climb_key(c: ClimbHighlight) -> tuple[Any, ...]:
    return (
        c.id,
        c.category,
        c.start_dist_m,
        c.end_dist_m,
        c.distance_m,
        c.elevation_gain_m,
        c.avg_grade_pct,
        c.max_grade_pct,
        c.fiets_score,
        c.summit_lat,
        c.summit_lon,
        c.summit_elev_m,
        c.name,
    )


def _dbt_climbs(db: Path) -> dict[str, list[tuple[Any, ...]]]:
    out: dict[str, list[tuple[Any, ...]]] = {}
    for row in _dbt_rows(
        db,
        """
        SELECT stage_id, climb_id, category, start_dist_m, end_dist_m, distance_m,
               elevation_gain_m, avg_grade_pct, max_grade_pct, fiets_score,
               summit_lat, summit_lon, summit_elev_m, name
        FROM fct_climbs ORDER BY stage_id, start_dist_m
        """,
    ):
        out.setdefault(row[0], []).append(tuple(row[1:]))
    return out


def _dwell_key(d: DwellStop) -> tuple[Any, ...]:
    assert d.started_at_utc is not None and d.ended_at_utc is not None
    return (
        d.id,
        d.lat,
        d.lon,
        d.started_at_utc.astimezone(UTC),
        d.ended_at_utc.astimezone(UTC),
        d.duration_s,
        d.suggested_icon,
    )


def _dbt_dwells(db: Path) -> dict[str, list[tuple[Any, ...]]]:
    out: dict[str, list[tuple[Any, ...]]] = {}
    for row in _dbt_rows(
        db,
        """
        SELECT stage_id, dwell_id, lat, lon, started_at_utc, ended_at_utc, duration_s,
               suggested_icon
        FROM fct_dwell_stops ORDER BY stage_id, started_at_utc
        """,
    ):
        out.setdefault(row[0], []).append(
            (row[1], row[2], row[3], row[4].astimezone(UTC), row[5].astimezone(UTC), *row[6:])
        )
    return out


def _assert_rows_close(
    actual: list[tuple[Any, ...]], expected: list[tuple[Any, ...]], *, label: str
) -> None:
    assert len(actual) == len(expected), f"{label}: {actual} != {expected}"
    for got, want in zip(actual, expected, strict=True):
        assert len(got) == len(want), label
        for g, w in zip(got, want, strict=True):
            if isinstance(w, float):
                assert g == pytest.approx(w, abs=1e-6), f"{label}: {got} != {want}"
            else:
                assert g == w, f"{label}: {got} != {want}"


@pytest.fixture(scope="module")
def parity(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("gold-parity")
    stages = _climb_stages() + _dwell_stages()
    paths = _write(stages, root / "silver")
    result = run_dbt_gold_build(root / "silver" / "*.parquet", root / "gold")
    bundles = {sid: extract_stage_highlights(p, stage_id=sid) for sid, p in paths.items()}
    return {
        "db": Path(result["duckdb_path"]),
        "bundles": bundles,
        "dbt_climbs": _dbt_climbs(Path(result["duckdb_path"])),
        "dbt_dwells": _dbt_dwells(Path(result["duckdb_path"])),
        "stages": {s.stage_id: s for s in stages},
    }


CLIMB_EXPECTED_COUNTS = {
    "climb-bridged-dip": 1,
    "climb-long-dip": 2,
    "climb-deep-dip": 2,
    "climb-null-elevation-nan": 1,
    "climb-null-elevation-in-dip-nan": 1,
    "climb-null-grade-nan": 1,
    "climb-gentle-grade": 1,
    "climb-segment-break": 2,
    "climb-none": 0,
}


@pytest.mark.parametrize("stage_id", sorted(CLIMB_EXPECTED_COUNTS))
def test_fct_climbs_matches_python_detection(parity: dict[str, Any], stage_id: str) -> None:
    python = [_climb_key(c) for c in parity["bundles"][stage_id].climbs]
    dbt = parity["dbt_climbs"].get(stage_id, [])
    assert len(python) == CLIMB_EXPECTED_COUNTS[stage_id]
    _assert_rows_close(dbt, python, label=stage_id)


@pytest.mark.parametrize(
    "base", ["climb-null-elevation", "climb-null-elevation-in-dip", "climb-null-grade"]
)
def test_fct_climbs_treats_null_like_nan(parity: dict[str, Any], base: str) -> None:
    nan_rows = [row[1:] for row in parity["dbt_climbs"][f"{base}-nan"]]
    null_rows = [row[1:] for row in parity["dbt_climbs"][f"{base}-null"]]
    assert null_rows
    assert null_rows == nan_rows


@pytest.mark.xfail(
    strict=True,
    reason="extract_stage_highlights reads NULL doubles from a masked array as 0.0, not NaN",
)
@pytest.mark.parametrize(
    "base", ["climb-null-elevation", "climb-null-elevation-in-dip", "climb-null-grade"]
)
def test_python_detection_sees_null_like_nan(parity: dict[str, Any], base: str) -> None:
    nan_keys = [_climb_key(c)[2:] for c in parity["bundles"][f"{base}-nan"].climbs]
    null_keys = [_climb_key(c)[2:] for c in parity["bundles"][f"{base}-null"].climbs]
    assert null_keys == nan_keys


def test_fct_climbs_bridges_a_dip_at_the_exact_limits(parity: dict[str, Any]) -> None:
    (climb,) = parity["dbt_climbs"]["climb-bridged-dip"]
    assert climb[4] == pytest.approx(92 * 25.0)
    assert climb[5] == pytest.approx(120.0)


DWELL_EXPECTED_COUNTS = {
    "dwell-stationary-cluster": 2,
    "dwell-slow-walker": 4,
    "dwell-slow-then-nan-speed": 1,
    **{f"dwell-{name}": 1 for name, *_ in MEAL_CASES},
}


@pytest.mark.parametrize("stage_id", sorted(DWELL_EXPECTED_COUNTS))
def test_fct_dwell_stops_matches_python_detection(parity: dict[str, Any], stage_id: str) -> None:
    python = [_dwell_key(d) for d in parity["bundles"][stage_id].dwell_stops]
    dbt = parity["dbt_dwells"].get(stage_id, [])
    assert len(python) == DWELL_EXPECTED_COUNTS[stage_id]
    _assert_rows_close(dbt, python, label=stage_id)


@pytest.mark.parametrize(("name", "lon", "start_utc", "expected"), MEAL_CASES)
def test_dwell_icon_uses_the_local_solar_hour(
    parity: dict[str, Any], name: str, lon: float, start_utc: str, expected: str
) -> None:
    del lon, start_utc
    (dbt_row,) = parity["dbt_dwells"][f"dwell-{name}"]
    (python_stop,) = parity["bundles"][f"dwell-{name}"].dwell_stops
    assert dbt_row[-1] == expected
    assert python_stop.suggested_icon == expected


def test_suggest_dwell_icon_rounds_half_away_from_zero() -> None:
    at = datetime(2024, 7, 1, 15, 5, tzinfo=UTC)
    assert _suggest_dwell_icon(at, 1900.0, -7.5) == "meal"
    assert _suggest_dwell_icon(at, 1900.0, -7.4999) == "coffee"
    assert _suggest_dwell_icon(at, 1900.0, 0.0) == "coffee"
    assert _suggest_dwell_icon(at, 15000.0, 0.0) == "tent"
    assert _suggest_dwell_icon(None, 1900.0, 0.0) == "coffee"


def test_stage_elapsed_is_the_wall_clock_span_and_zero_with_a_null_timestamp(
    parity: dict[str, Any],
) -> None:
    rows = dict(
        _dbt_rows(
            parity["db"],
            "SELECT stage_id, elapsed_seconds FROM mart_stage_summary",
        )
    )
    walker = parity["stages"]["dwell-slow-walker"]
    last_ts = walker.points[-1].ts_s
    assert last_ts is not None
    assert rows["dwell-slow-walker"] == pytest.approx(last_ts)
    assert rows["dwell-stationary-cluster"] == 0.0
    assert rows["climb-segment-break"] == pytest.approx(400.0 + 30 * 10.0)


def test_daily_summary_pools_samples_and_sums_stage_spans(tmp_path: Path) -> None:
    def hr_stage(stage_id: str, count: int, hr: int, watts: int | None, day: int) -> Stage:
        pts = [
            Pt(
                i * 10.0,
                None,
                ts_s=i * 60.0,
                hr=hr if i < count else None,
                watts=watts if i < count else None,
                cadence=hr // 2 if i < count else None,
            )
            for i in range(40)
        ]
        return Stage(stage_id, pts, t0=datetime(2024, 7, day, 8, 0, tzinfo=UTC))

    stages = [
        hr_stage("pool-a", 10, 100, 150, 1),
        hr_stage("pool-b", 30, 200, 250, 1),
        hr_stage("pool-c", 0, 0, None, 1),
        hr_stage("pool-d", 5, 90, None, 2),
    ]
    _write(stages, tmp_path / "silver")
    result = run_dbt_gold_build(tmp_path / "silver" / "*.parquet", tmp_path / "gold")
    db = Path(result["duckdb_path"])

    stage_rows = {
        r[0]: r[1:]
        for r in _dbt_rows(
            db,
            """
            SELECT stage_id, hr_sample_count, watts_sample_count, cadence_sample_count,
                   avg_hr_bpm, elapsed_seconds
            FROM mart_stage_summary
            """,
        )
    }
    assert stage_rows["pool-a"][:3] == (10, 10, 10)
    assert stage_rows["pool-b"][:3] == (30, 30, 30)
    assert stage_rows["pool-c"][:3] == (0, 0, 0)
    assert stage_rows["pool-c"][3] is None
    assert stage_rows["pool-d"][:3] == (5, 0, 5)

    daily = {
        r[0]: r[1:]
        for r in _dbt_rows(
            db,
            """
            SELECT CAST(trip_date AS VARCHAR), avg_hr_bpm, avg_watts, avg_cadence,
                   total_elapsed_seconds
            FROM mart_trip_daily_summary
            """,
        )
    }
    assert daily["2024-07-01"][0] == pytest.approx((10 * 100 + 30 * 200) / 40)
    assert daily["2024-07-01"][1] == pytest.approx((10 * 150 + 30 * 250) / 40)
    assert daily["2024-07-01"][2] == pytest.approx((10 * 50 + 30 * 100) / 40)
    assert daily["2024-07-01"][3] == pytest.approx(3 * 39 * 60.0)
    assert daily["2024-07-02"][0] == pytest.approx(90.0)
    assert daily["2024-07-02"][1] is None


@pytest.mark.parametrize("drifting", [False, True])
def test_dwell_model_handles_a_30k_point_stationary_island(tmp_path: Path, drifting: bool) -> None:
    count = 30_000
    pts = [
        Pt(
            0.0,
            None,
            ts_s=float(i),
            north_m=(i * 0.01 if drifting else (3.0 if i % 2 else 0.0)),
            speed=0.1,
            moving=False,
        )
        for i in range(count)
    ]
    stage = Stage("island", pts)
    paths = _write([stage], tmp_path / "silver")

    started = time.perf_counter()
    result = run_dbt_gold_build(
        tmp_path / "silver" / "*.parquet", tmp_path / "gold", timeout_seconds=300.0
    )
    build_s = time.perf_counter() - started

    run_results = json.loads(
        (Path(result["duckdb_path"]).parent / ".dbt_target" / "run_results.json").read_text()
    )
    model_s = next(
        r["execution_time"]
        for r in run_results["results"]
        if r["unique_id"].endswith(".fct_dwell_stops")
    )
    print(f"island drifting={drifting}: fct_dwell_stops {model_s:.2f}s, whole build {build_s:.2f}s")
    assert model_s < 30.0

    python = [
        _dwell_key(d)
        for d in extract_stage_highlights(paths["island"], stage_id="island").dwell_stops
    ]
    dbt = _dbt_dwells(Path(result["duckdb_path"])).get("island", [])
    assert len(python) >= (9 if drifting else 1)
    assert drifting or len(python) == 1
    _assert_rows_close(dbt, python, label="island")


def test_dwell_model_is_linear_on_a_jittery_stationary_island(tmp_path: Path) -> None:
    rng = random.Random(7)  # noqa: S311 - seeded test data
    pts = [
        Pt(
            0.0,
            None,
            ts_s=i * 200.0,
            north_m=rng.uniform(-40.0, 40.0),
            east_m=rng.uniform(-40.0, 40.0),
            speed=0.1,
            moving=False,
        )
        for i in range(10_000)
    ]
    paths = _write([Stage("jitter", pts)], tmp_path / "silver")

    started = time.perf_counter()
    result = run_dbt_gold_build(
        tmp_path / "silver" / "*.parquet", tmp_path / "gold", timeout_seconds=600.0
    )
    build_s = time.perf_counter() - started

    run_results = json.loads(
        (Path(result["duckdb_path"]).parent / ".dbt_target" / "run_results.json").read_text()
    )
    model_s = next(
        r["execution_time"]
        for r in run_results["results"]
        if r["unique_id"].endswith(".fct_dwell_stops")
    )
    print(f"jitter island: fct_dwell_stops {model_s:.2f}s, whole build {build_s:.2f}s")
    assert model_s < 30.0

    python = [
        _dwell_key(d)
        for d in extract_stage_highlights(paths["jitter"], stage_id="jitter").dwell_stops
    ]
    dbt = _dbt_dwells(Path(result["duckdb_path"])).get("jitter", [])
    assert len(python) > 1000
    _assert_rows_close(dbt, python, label="jitter")
