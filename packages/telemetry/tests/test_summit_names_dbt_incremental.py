from __future__ import annotations

from pathlib import Path

import duckdb
from summit_support import Feature, write_climb_stage, write_summit_names
from trip_telemetry import run_dbt_gold_build

SUMMIT = 3600.0


def _names(tmp_path: Path, name: str, build: str) -> Path:
    return write_summit_names(
        tmp_path / f"names-{build}.parquet", [Feature(1, name, "pass", SUMMIT, 10.0, None, 0)]
    )


def _read(result: dict[str, object], sql: str) -> list[tuple[object, ...]]:
    con = duckdb.connect(str(result["duckdb_path"]), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _climbs(result: dict[str, object]) -> list[tuple[object, ...]]:
    return _read(
        result,
        "SELECT stage_id, summit_name, summit_names_build_id FROM fct_climbs ORDER BY stage_id",
    )


def _passes(result: dict[str, object]) -> list[tuple[object, ...]]:
    return _read(result, "SELECT stage_id, passes FROM mart_stage_geo_context ORDER BY stage_id")


def test_unchanged_stages_get_the_first_build_on_an_incremental_run(tmp_path: Path) -> None:
    silver = tmp_path / "silver"
    write_climb_stage(silver, stage_id="s-old")
    gold = tmp_path / "gold"
    first = run_dbt_gold_build(silver / "*.parquet", gold)
    assert _climbs(first) == [("s-old", None, None)]

    second = run_dbt_gold_build(
        silver / "*.parquet",
        gold,
        summit_names_path=_names(tmp_path, "Colle Uno", "2026-11-30"),
        summit_names_build_id="2026-11-30",
    )

    assert _climbs(second) == [("s-old", "Colle Uno", "2026-11-30")]
    assert _passes(second) == [("s-old", ["Colle Uno"])]


def test_unchanged_stages_are_renamed_when_the_build_switches(tmp_path: Path) -> None:
    silver = tmp_path / "silver"
    write_climb_stage(silver, stage_id="s-old", stage_index=0)
    gold = tmp_path / "gold"
    run_dbt_gold_build(
        silver / "*.parquet",
        gold,
        summit_names_path=_names(tmp_path, "Colle Uno", "2026-11-23"),
        summit_names_build_id="2026-11-23",
    )

    write_climb_stage(silver, stage_id="s-new", stage_index=0)
    switched = run_dbt_gold_build(
        silver / "*.parquet",
        gold,
        summit_names_path=_names(tmp_path, "Colle Due", "2026-11-30"),
        summit_names_build_id="2026-11-30",
    )

    assert _climbs(switched) == [
        ("s-new", "Colle Due", "2026-11-30"),
        ("s-old", "Colle Due", "2026-11-30"),
    ]
    assert _passes(switched) == [("s-new", ["Colle Due"]), ("s-old", ["Colle Due"])]


def test_a_run_without_a_build_after_a_build_drops_the_names(tmp_path: Path) -> None:
    silver = tmp_path / "silver"
    write_climb_stage(silver, stage_id="s-old")
    gold = tmp_path / "gold"
    run_dbt_gold_build(
        silver / "*.parquet",
        gold,
        summit_names_path=_names(tmp_path, "Colle Uno", "2026-11-23"),
        summit_names_build_id="2026-11-23",
    )

    plain = run_dbt_gold_build(silver / "*.parquet", gold)

    assert _climbs(plain) == [("s-old", None, None)]
    assert _passes(plain) == [("s-old", [])]


def test_a_run_that_keeps_the_stored_names_does_not_rename_or_recompute_unchanged_stages(
    tmp_path: Path,
) -> None:
    silver = tmp_path / "silver"
    write_climb_stage(silver, stage_id="s-old", stage_index=0)
    gold = tmp_path / "gold"
    first = run_dbt_gold_build(
        silver / "*.parquet",
        gold,
        summit_names_path=_names(tmp_path, "Colle Uno", "2026-11-23"),
        summit_names_build_id="2026-11-23",
    )
    stamp = "SELECT _dbt_invocation_id FROM mart_stage_summary WHERE stage_id = 's-old'"
    before = _read(first, stamp)

    write_climb_stage(silver, stage_id="s-new", stage_index=0)
    kept = run_dbt_gold_build(silver / "*.parquet", gold, summit_names_keep_stored=True)

    assert _climbs(kept) == [
        ("s-new", None, None),
        ("s-old", "Colle Uno", "2026-11-23"),
    ]
    assert _passes(kept) == [("s-new", []), ("s-old", ["Colle Uno"])]
    assert _read(kept, stamp) == before

    later = run_dbt_gold_build(
        silver / "*.parquet",
        gold,
        summit_names_path=_names(tmp_path, "Colle Due", "2026-11-30"),
        summit_names_build_id="2026-11-30",
    )
    assert _climbs(later) == [
        ("s-new", "Colle Due", "2026-11-30"),
        ("s-old", "Colle Due", "2026-11-30"),
    ]


def test_incremental_run_upgrades_a_gold_database_without_the_build_column(
    tmp_path: Path,
) -> None:
    silver = tmp_path / "silver"
    write_climb_stage(silver, stage_id="s-old")
    gold = tmp_path / "gold"
    names = _names(tmp_path, "Colle Uno", "2026-11-30")
    built = run_dbt_gold_build(
        silver / "*.parquet", gold, summit_names_path=names, summit_names_build_id="2026-11-30"
    )
    con = duckdb.connect(str(built["duckdb_path"]))
    try:
        con.execute("ALTER TABLE fct_climbs DROP COLUMN summit_names_build_id")
    finally:
        con.close()

    upgraded = run_dbt_gold_build(
        silver / "*.parquet", gold, summit_names_path=names, summit_names_build_id="2026-11-30"
    )

    assert _climbs(upgraded) == [("s-old", "Colle Uno", "2026-11-30")]


def test_the_build_id_must_be_a_plain_identifier(tmp_path: Path) -> None:
    import pytest

    with pytest.raises(ValueError, match="summit_names_build_id"):
        run_dbt_gold_build(
            tmp_path / "*.parquet", tmp_path / "gold", summit_names_build_id="a'; DROP TABLE x"
        )
