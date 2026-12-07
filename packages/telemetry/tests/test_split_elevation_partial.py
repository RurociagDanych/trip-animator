"""Split elevation semantics for partial elevation coverage and stale events sidecars."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pyarrow.parquet as pq  # type: ignore[import-untyped]
from trip_telemetry import (
    EVENTS_SIDECAR_VERSION,
    build_silver_dataframe,
    extract_stage_highlights,
    parse_gpx_bytes,
    parse_stage_events_parquet_bytes,
    serialize_stage_events_parquet_bytes,
    write_silver_parquet,
)

# Constructed fictional track; roughly 111 m per 0.001 degree of latitude.
_POINT_COUNT = 31
_FULL_ELEVATION_LAST_INDEX = 9
_ISOLATED_ELEVATION_INDEX = 22


def _partial_elevation_gpx() -> bytes:
    """Build a ~3.3 km track whose first points climb, one later point has elevation, rest none."""
    t0 = datetime(2001, 1, 1, 8, 0, tzinfo=UTC)
    pts = []
    for i in range(_POINT_COUNT):
        if i <= _FULL_ELEVATION_LAST_INDEX:
            ele = f"<ele>{100 + i * 3:.1f}</ele>"
        elif i == _ISOLATED_ELEVATION_INDEX:
            ele = "<ele>500.0</ele>"
        else:
            ele = ""
        ts = (t0 + timedelta(seconds=30 * i)).isoformat().replace("+00:00", "Z")
        pts.append(
            f'<trkpt lat="{0.1 + i * 0.001:.4f}" lon="0.2000">{ele}<time>{ts}</time></trkpt>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1" creator="t" '
        'xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>'
        + "".join(pts)
        + "</trkseg></trk></gpx>"
    ).encode()


def _bundle(tmp_path: Path):  # type: ignore[no-untyped-def]
    df, _ = build_silver_dataframe(
        parse_gpx_bytes(_partial_elevation_gpx()), trip_id="proj", stage_id="stage"
    )
    return extract_stage_highlights(
        write_silver_parquet(df, tmp_path / "stage.parquet"), stage_id="stage"
    )


def test_split_elevation_follows_partial_coverage_like_dbt_fct_splits(tmp_path: Path) -> None:
    """Values match dbt fct_splits for the same track (see dbt/models/marts/fct_splits.sql)."""
    splits = {s.split_index: s for s in _bundle(tmp_path).splits}

    assert (splits[1].elev_gain_m, splits[1].elev_loss_m) == (24.0, 0.0)
    # Elevation only at the edge shared with split 1 still yields a delta.
    assert (splits[2].elev_gain_m, splits[2].elev_loss_m) == (3.0, 0.0)
    # A single elevated point has no neighbour to diff against, so it is 0.0 and not null.
    assert (splits[3].elev_gain_m, splits[3].elev_loss_m) == (0.0, 0.0)
    assert (splits[4].elev_gain_m, splits[4].elev_loss_m) == (None, None)


def test_events_sidecar_v1_is_rejected_so_stale_zero_split_elevation_is_recomputed(
    tmp_path: Path,
) -> None:
    raw = serialize_stage_events_parquet_bytes(
        _bundle(tmp_path),
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    assert (
        parse_stage_events_parquet_bytes(
            raw,
            silver_object_key="silver/p/s.parquet",
            etl_version=1,
        )
        is not None
    )

    table = pq.read_table(io.BytesIO(raw))
    meta = dict(table.schema.metadata or {})
    meta[b"events_version"] = b"1"
    assert EVENTS_SIDECAR_VERSION != 1
    buf = io.BytesIO()
    pq.write_table(table.replace_schema_metadata(meta), buf)

    assert (
        parse_stage_events_parquet_bytes(
            buf.getvalue(),
            silver_object_key="silver/p/s.parquet",
            etl_version=1,
        )
        is None
    )
