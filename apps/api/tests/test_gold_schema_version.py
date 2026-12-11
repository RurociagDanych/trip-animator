"""Gold schema version gate for the DuckDB-backed analytics endpoints."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb
import pytest
from trip_api import gold_schema
from trip_api.gold_schema import GOLD_SCHEMA_MIN_VERSION, gold_schema_supported
from trip_api.routers.analytics import (
    _query_gold_countries_and_stages,
    _query_gold_heatmap_cells,
)
from trip_telemetry import (
    ParsedTrack,
    TrackPoint,
    build_silver_dataframe,
    run_dbt_gold_build,
    write_silver_parquet,
)

if TYPE_CHECKING:
    from conftest import HarnessFactory

TRIP = "11111111-1111-1111-1111-111111111111"
STAGE = "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def _reset_warned() -> None:
    gold_schema.reset_warned_versions()


def _make_gold(path: Path, version: int | None, *, rows: int = 1) -> Path:
    con = duckdb.connect(str(path))
    try:
        con.execute(
            "CREATE TABLE mart_stage_geo_context "
            "(trip_id VARCHAR, stage_id VARCHAR, primary_country VARCHAR)"
        )
        con.execute(
            "INSERT INTO mart_stage_geo_context VALUES (?, ?, 'Country One')", [TRIP, STAGE]
        )
        con.execute("CREATE TABLE mart_stage_summary (trip_id VARCHAR, stage_id VARCHAR)")
        con.execute("INSERT INTO mart_stage_summary VALUES (?, ?)", [TRIP, STAGE])
        con.execute(
            "CREATE TABLE mart_spatial_coverage_h3 "
            "(trip_id VARCHAR, stage_id VARCHAR, year INTEGER, h3_index VARCHAR, "
            "center_lat DOUBLE, center_lon DOUBLE, point_count BIGINT, stage_count INTEGER)"
        )
        con.execute(
            "INSERT INTO mart_spatial_coverage_h3 VALUES (?, ?, 2001, 'hex_1_2', 1.0, 2.0, 7, 1)",
            [TRIP, STAGE],
        )
        if version is not None:
            con.execute(
                "CREATE TABLE gold_schema_info (schema_version INTEGER, built_at TIMESTAMP)"
            )
            for _ in range(rows):
                con.execute("INSERT INTO gold_schema_info VALUES (?, now()::TIMESTAMP)", [version])
    finally:
        con.close()
    return path


def _supported(path: Path) -> bool:
    con = duckdb.connect(str(path), read_only=True)
    try:
        return gold_schema_supported(con, path)
    finally:
        con.close()


@pytest.mark.parametrize(
    ("version", "supported"),
    [
        (None, False),
        (GOLD_SCHEMA_MIN_VERSION - 1, False),
        (GOLD_SCHEMA_MIN_VERSION, True),
        (GOLD_SCHEMA_MIN_VERSION + 1, True),
    ],
    ids=["missing", "lower", "equal", "higher"],
)
def test_version_check_and_fallback_results(
    tmp_path: Path, version: int | None, supported: bool
) -> None:
    db = _make_gold(tmp_path / "gold.duckdb", version)
    assert _supported(db) is supported

    countries, stage_ids = _query_gold_countries_and_stages(db, [TRIP])
    cells = _query_gold_heatmap_cells(db, [TRIP], stage_ids=[STAGE])
    if supported:
        assert countries == {"Country One"}
        assert stage_ids == {STAGE}
        assert [(c.h3_index, c.point_count) for c in cells] == [("hex_1_2", 7)]
    else:
        assert (countries, stage_ids) == (set(), set())
        assert cells == []


def test_warns_once_per_path_and_version(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    old = _make_gold(tmp_path / "old.duckdb", None)
    other = _make_gold(tmp_path / "other.duckdb", GOLD_SCHEMA_MIN_VERSION - 1)
    with caplog.at_level(logging.WARNING, logger="trip_api.gold_schema"):
        for _ in range(3):
            _supported(old)
        assert len(caplog.records) == 1
        _supported(other)
        _supported(other)
        assert len(caplog.records) == 2
    first, second = (r.getMessage() for r in caplog.records)
    assert "missing" in first
    assert str(GOLD_SCHEMA_MIN_VERSION) in first
    assert str(GOLD_SCHEMA_MIN_VERSION - 1) in second


def test_same_path_logs_again_when_the_version_changes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = _make_gold(tmp_path / "gold.duckdb", None)
    with caplog.at_level(logging.WARNING, logger="trip_api.gold_schema"):
        _supported(db)
        _supported(db)
        db.unlink()
        _make_gold(db, GOLD_SCHEMA_MIN_VERSION - 1)
        _supported(db)
        _supported(db)
    assert len(caplog.records) == 2


def test_file_replaced_in_place_is_rechecked_without_caching(tmp_path: Path) -> None:
    db = _make_gold(tmp_path / "gold.duckdb", GOLD_SCHEMA_MIN_VERSION - 1)
    assert _supported(db) is False
    db.unlink()
    _make_gold(db, GOLD_SCHEMA_MIN_VERSION)
    assert _supported(db) is True


def _climbing_track() -> ParsedTrack:
    base = datetime(2001, 7, 1, 8, 0, tzinfo=UTC)
    pts = [
        TrackPoint(
            lat=0.12 + i * 0.0012,
            lon=0.34 + i * 0.0004,
            elev_m=1000.0 + i * 10.0,
            ts_utc=base + timedelta(seconds=i * 60),
        )
        for i in range(20)
    ]
    return ParsedTrack(
        points=pts, point_count=len(pts), segment_count=1, has_timestamps=True, has_elevation=True
    )


def test_queries_work_against_a_dbt_built_gold_db(tmp_path: Path) -> None:
    df, _ = build_silver_dataframe(_climbing_track(), trip_id=TRIP, stage_id=STAGE)
    silver = tmp_path / "silver"
    write_silver_parquet(df, silver / "stage.parquet")
    gold_dir = tmp_path / "gold"
    result = run_dbt_gold_build(silver / "*.parquet", gold_dir)
    db = Path(result["duckdb_path"])

    con = duckdb.connect(str(db), read_only=True)
    try:
        row = con.execute("SELECT schema_version, built_at FROM gold_schema_info").fetchall()
    finally:
        con.close()
    assert len(row) == 1
    assert row[0][0] >= GOLD_SCHEMA_MIN_VERSION
    assert row[0][1] is not None

    assert _supported(db) is True
    _, stage_ids = _query_gold_countries_and_stages(db, [TRIP])
    assert stage_ids == {STAGE}
    cells = _query_gold_heatmap_cells(db, [TRIP], stage_ids=[STAGE], year=2001)
    assert cells
    assert sum(c.point_count for c in cells) == 20
    assert _query_gold_heatmap_cells(db, [TRIP], stage_ids=[STAGE], year=1999) == []
    assert _query_gold_heatmap_cells(db, [TRIP]) != []


def test_endpoints_return_gold_unavailable_results_on_a_stale_gold_db(
    make_harness: HarnessFactory, tmp_path: Path
) -> None:
    gold_dir = tmp_path / "gold_data"
    gold_dir.mkdir()
    h = make_harness(gold_output_dir=str(gold_dir), rate_limit_gpx_max=30)
    alice_id = h.create_user("alice@example.com").id
    alice, csrf = h.login_client("alice@example.com")
    proj = alice.post(
        "/api/v1/projects", json={"title": "Stale"}, headers={"X-CSRF-Token": csrf}
    ).json()["id"]
    gpx = (
        b'<?xml version="1.0"?><gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">'
        b"<trk><trkseg>"
        b'<trkpt lat="0.1" lon="0.1"><ele>10</ele><time>2001-01-01T08:00:00Z</time></trkpt>'
        b'<trkpt lat="0.101" lon="0.101"><ele>20</ele><time>2001-01-01T08:05:00Z</time></trkpt>'
        b"</trkseg></trk></gpx>"
    )
    stage = alice.post(
        f"/api/v1/projects/{proj}/gpx",
        files={"file": ("a.gpx", gpx, "application/gpx+xml")},
        headers={"X-CSRF-Token": csrf},
    ).json()["id"]
    user_db = gold_dir / "users" / str(alice_id) / "trip_analytics.duckdb"
    user_db.parent.mkdir(parents=True)
    _make_gold(user_db, None)
    con = duckdb.connect(str(user_db))
    con.execute("UPDATE mart_stage_geo_context SET trip_id = ?, stage_id = ?", [proj, stage])
    con.execute("UPDATE mart_spatial_coverage_h3 SET trip_id = ?, stage_id = ?", [proj, stage])
    con.close()

    career = alice.get("/api/v1/analytics/career")
    assert career.status_code == 200, career.text
    assert career.json()["countries_visited"] == []
    heatmap = alice.get("/api/v1/analytics/heatmap")
    assert heatmap.status_code == 200, heatmap.text
    assert heatmap.json()["hex_cells"] == []
    assert len(heatmap.json()["trips"]) == 1
