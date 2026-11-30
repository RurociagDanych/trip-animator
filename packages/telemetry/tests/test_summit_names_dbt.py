from __future__ import annotations

from pathlib import Path

import duckdb
import polars as pl
import pytest
import yaml
from summit_support import Feature, write_climb_stage, write_gap_stage, write_summit_names
from trip_telemetry import (
    SUMMIT_NAME_CANDIDATE_RADIUS_M,
    SUMMIT_NAME_PEAK_ELEVATION_TOLERANCE_M,
    SUMMIT_NAME_TRACK_RADIUS_M,
    SUMMIT_NAME_TRACK_TAIL_M,
    SummitNames,
    extract_stage_highlights,
    run_dbt_gold_build,
)
from trip_telemetry.gpx_parser import EARTH_RADIUS_M

SUMMIT = 3600.0
REPO_ROOT = Path(__file__).resolve().parents[3]


def _scenarios(summit_elev: float) -> dict[str, list[Feature]]:
    return {
        "no-features": [],
        "pass-140-m": [Feature(1, "Pass 140", "pass", SUMMIT, 140.0, None)],
        "pass-160-m": [Feature(1, "Pass 160", "pass", SUMMIT, 160.0, None)],
        "peak-40-m-higher": [Feature(1, "Peak high", "peak", SUMMIT, 20.0, summit_elev + 40.0)],
        "saddle-far-elevation": [
            Feature(1, "Saddle low", "saddle", SUMMIT, 5.0, summit_elev - 300.0)
        ],
        "tie-goes-to-pass": [
            Feature(1, "Tied peak", "peak", SUMMIT, 50.0, None),
            Feature(2, "Tied saddle", "saddle", SUMMIT, 50.0, None),
            Feature(3, "Tied pass", "pass", SUMMIT, 50.0, None),
        ],
        "nearest-to-track-wins": [
            Feature(1, "Far pass", "pass", SUMMIT, 100.0, None),
            Feature(2, "Near peak", "peak", SUMMIT - 100.0, 30.0, None),
        ],
        "beyond-500-m": [Feature(1, "Too far", "pass", SUMMIT - 600.0, 0.0, None)],
    }


def test_dbt_climb_model_gives_the_same_summit_names_as_python_detection(tmp_path: Path) -> None:
    silver_dir = tmp_path / "silver"
    stage_paths: dict[str, Path] = {}
    for index, scenario in enumerate(_scenarios(0.0)):
        stage_paths[scenario] = write_climb_stage(silver_dir, stage_id=scenario, stage_index=index)
    baseline = extract_stage_highlights(stage_paths["no-features"], stage_id="no-features")
    summit_elev = baseline.climbs[0].summit_elev_m

    all_features: list[Feature] = []
    for index, features in enumerate(_scenarios(summit_elev).values()):
        for f in features:
            all_features.append(f._replace(stage=index, osm_id=len(all_features) + 1))
    names_path = write_summit_names(tmp_path / "summit_names.parquet", all_features)
    names = SummitNames.from_parquet(names_path, "2026-11-30")

    python_climbs: dict[str, tuple[str | None, str | None]] = {}
    python_passes: dict[str, list[str]] = {}
    for scenario, path in stage_paths.items():
        bundle = extract_stage_highlights(path, stage_id=scenario, summit_names=names)
        assert len(bundle.climbs) == 1
        climb = bundle.climbs[0]
        python_climbs[scenario] = (climb.summit_name, climb.name if climb.summit_name else None)
        python_passes[scenario] = list(bundle.geo_context.passes)

    result = run_dbt_gold_build(
        silver_dir / "*.parquet", tmp_path / "gold", summit_names_path=names_path
    )
    con = duckdb.connect(str(result["duckdb_path"]), read_only=True)
    try:
        dbt_climbs = {
            stage_id: (summit_name, name if summit_name else None)
            for stage_id, summit_name, name in con.execute(
                "SELECT stage_id, summit_name, name FROM fct_climbs"
            ).fetchall()
        }
        dbt_passes = {
            stage_id: list(passes)
            for stage_id, passes in con.execute(
                "SELECT stage_id, passes FROM mart_stage_geo_context"
            ).fetchall()
        }
    finally:
        con.close()

    assert dbt_climbs == python_climbs
    assert dbt_passes == python_passes
    assert {k: v[0] for k, v in python_climbs.items()} == {
        "no-features": None,
        "pass-140-m": "Pass 140",
        "pass-160-m": None,
        "peak-40-m-higher": None,
        "saddle-far-elevation": "Saddle low",
        "tie-goes-to-pass": "Tied pass",
        "nearest-to-track-wins": "Near peak",
        "beyond-500-m": None,
    }
    assert python_passes["pass-140-m"] == ["Pass 140"]
    assert python_passes["tie-goes-to-pass"] == ["Tied pass"]
    assert python_passes["nearest-to-track-wins"] == []


def test_dbt_without_a_summit_names_file_names_climbs_generically(tmp_path: Path) -> None:
    silver_dir = tmp_path / "silver"
    write_climb_stage(silver_dir, stage_id="stage-plain")
    result = run_dbt_gold_build(silver_dir / "*.parquet", tmp_path / "gold")
    con = duckdb.connect(str(result["duckdb_path"]), read_only=True)
    try:
        rows = con.execute("SELECT summit_name, name FROM fct_climbs").fetchall()
        passes = con.execute("SELECT passes FROM mart_stage_geo_context").fetchall()
    finally:
        con.close()
    assert len(rows) == 1
    assert rows[0][0] is None
    assert rows[0][1].startswith("Climb 1 (")
    assert passes == [([],)]


def test_dbt_project_vars_match_the_python_thresholds() -> None:
    project = yaml.safe_load((REPO_ROOT / "dbt" / "dbt_project.yml").read_text())
    dbt_vars = project["vars"]
    assert dbt_vars["summit_name_candidate_radius_m"] == SUMMIT_NAME_CANDIDATE_RADIUS_M
    assert dbt_vars["summit_name_track_radius_m"] == SUMMIT_NAME_TRACK_RADIUS_M
    assert dbt_vars["summit_name_peak_elevation_tolerance_m"] == (
        SUMMIT_NAME_PEAK_ELEVATION_TOLERANCE_M
    )
    assert dbt_vars["summit_name_track_tail_m"] == SUMMIT_NAME_TRACK_TAIL_M
    assert dbt_vars["earth_radius_m"] == EARTH_RADIUS_M


def test_run_dbt_gold_build_refuses_unsafe_summit_names_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="summit_names_path"):
        run_dbt_gold_build(
            tmp_path / "*.parquet", tmp_path / "gold", summit_names_path=tmp_path / "a'b.parquet"
        )


def _with_nan_point(path: Path, *, row: int) -> Path:
    df = pl.read_parquet(path)
    hit = pl.int_range(pl.len()) == row
    df.with_columns(
        pl.when(hit).then(float("nan")).otherwise(pl.col("lat")).alias("lat"),
        pl.when(hit).then(float("nan")).otherwise(pl.col("lon")).alias("lon"),
    ).write_parquet(path)
    return path


def test_dbt_matches_python_on_multi_climb_loop_gap_and_clipped_tail_stages(
    tmp_path: Path,
) -> None:
    silver_dir = tmp_path / "silver"
    stages = {
        "multi": write_climb_stage(
            silver_dir,
            stage_id="multi",
            stage_index=0,
            legs=[(3600.0, 3000.0, 30, 1000.0), (7200.0, 3000.0, 40, 1300.0)],
        ),
        "sym-tie": write_climb_stage(silver_dir, stage_id="sym-tie", stage_index=1),
        "loop": write_climb_stage(
            silver_dir,
            stage_id="loop",
            stage_index=2,
            legs=[
                (5000.0, 0.0, 20, 1150.0),
                (5000.0, 200.0, 3, 1150.0),
                (3000.0, 200.0, 25, 1100.0),
            ],
        ),
        "bounds": write_climb_stage(silver_dir, stage_id="bounds", stage_index=3),
        "gap": write_gap_stage(silver_dir, stage_id="gap", stage_index=4),
        "nan-point": _with_nan_point(
            write_climb_stage(
                silver_dir,
                stage_id="nan-point",
                stage_index=6,
                legs=[(SUMMIT, 300.0, 1, 1250.0), (SUMMIT, 600.0, 1, 1250.0)],
            ),
            row=40,
        ),
        "clipped-tail": write_climb_stage(
            silver_dir,
            stage_id="clipped-tail",
            stage_index=5,
            legs=[(SUMMIT + 800.0, 0.0, 10, 1200.0), (SUMMIT - 600.0, 300.0, 1, 1100.0)],
        ),
    }
    elev = extract_stage_highlights(stages["bounds"], stage_id="bounds").climbs[0].summit_elev_m
    features = [
        Feature(1, "Summit one", "pass", SUMMIT, 40.0, None, 0),
        Feature(2, "Summit two", "saddle", 7200.0, 3040.0, None, 0),
        Feature(3, "West pass", "pass", SUMMIT - 100.0, -73.0, None, 1),
        Feature(4, "East pass", "pass", SUMMIT - 100.0, 73.0, None, 1),
        Feature(5, "Loop peak", "peak", SUMMIT + 100.0, 200.0, None, 2),
        Feature(6, "Peak plus 30", "peak", SUMMIT, 10.0, elev + 30.0, 3),
        Feature(7, "Gap saddle", "saddle", SUMMIT, 200.0, None, 4),
        Feature(8, "Clipped away", "pass", SUMMIT, 171.4, None, 5),
        Feature(9, "Joined segment", "pass", SUMMIT, 300.0, None, 6),
    ]
    names_path = write_summit_names(tmp_path / "summit_names.parquet", features)
    names = SummitNames.from_parquet(names_path, "2026-11-30")

    python_result: dict[str, tuple[list[tuple[str | None, float]], list[str]]] = {}
    for stage_id, path in stages.items():
        bundle = extract_stage_highlights(path, stage_id=stage_id, summit_names=names)
        python_result[stage_id] = (
            [(c.summit_name, c.summit_elev_m) for c in bundle.climbs],
            list(bundle.geo_context.passes),
        )

    result = run_dbt_gold_build(
        silver_dir / "*.parquet", tmp_path / "gold", summit_names_path=names_path
    )
    con = duckdb.connect(str(result["duckdb_path"]), read_only=True)
    try:
        dbt_climbs: dict[str, list[tuple[str | None, float]]] = {s: [] for s in stages}
        for stage_id, summit_name, summit_elev in con.execute(
            "SELECT stage_id, summit_name, summit_elev_m FROM fct_climbs ORDER BY climb_id"
        ).fetchall():
            dbt_climbs[stage_id].append((summit_name, summit_elev))
        dbt_passes = {
            stage_id: list(passes)
            for stage_id, passes in con.execute(
                "SELECT stage_id, passes FROM mart_stage_geo_context"
            ).fetchall()
        }
    finally:
        con.close()

    for stage_id in stages:
        assert (dbt_climbs[stage_id], dbt_passes[stage_id]) == python_result[stage_id], stage_id
    assert [name for name, _ in python_result["multi"][0]] == ["Summit one", "Summit two"]
    assert python_result["sym-tie"][0][0][0] == "West pass"
    assert python_result["loop"][0][0][0] is None
    assert python_result["bounds"][0][0][0] == "Peak plus 30"
    assert python_result["clipped-tail"][0][0][0] is None
    assert python_result["nan-point"][0][0][0] == "Joined segment"
