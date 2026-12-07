from __future__ import annotations

import gzip
import io
import json
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from trip_telemetry import (
    CHART_CACHE_SCHEMA_VERSION,
    EVENTS_SIDECAR_VERSION,
    LOD_CACHE_SCHEMA_VERSION,
    StageEventsBundle,
    StageGeoContext,
    build_chart_cache_payload,
    build_lod_cache_payload,
    cache_provenance_matches,
    extract_lod_feature_from_cache,
    parse_chart_cache_payload,
    parse_lod_cache_payload,
    parse_stage_events_parquet_bytes,
    serialize_stage_events_parquet_bytes,
    trim_values_match,
    validate_cache_provenance,
)

SAMPLE_TUPLES = [
    (45.0, 7.0, 0),
    (45.001, 7.001, 0),
    (45.002, 7.002, 0),
]

SAMPLE_PROFILE: list[dict[str, Any]] = [
    {
        "dist_m": 0.0,
        "cum_dist_m": 0.0,
        "elev_m": 1000.0,
        "speed_mps": 3.0,
        "grade_pct": 2.0,
        "hr_bpm": 140.0,
        "watts": 200.0,
        "ts_utc": "2024-01-01T08:00:00+00:00",
    },
    {
        "dist_m": 100.0,
        "cum_dist_m": 100.0,
        "elev_m": 1010.0,
        "speed_mps": 3.2,
        "grade_pct": 3.0,
        "hr_bpm": 145.0,
        "watts": 210.0,
        "ts_utc": "2024-01-01T08:00:30+00:00",
    },
]

SAMPLE_BUNDLE = StageEventsBundle(
    stage_id="stage-1",
    trim_start_s=10.0,
    trim_end_s=120.0,
    climbs=[],
    splits=[],
    dwell_stops=[],
    peak_efforts=[],
    geo_context=StageGeoContext(stage_id="stage-1"),
)


def test_trim_values_match_semantics() -> None:
    assert trim_values_match(None, None) is True
    assert trim_values_match(10.0, 10.0 + 1e-7) is True
    assert trim_values_match(10.0, 10.1) is False
    assert trim_values_match(None, 10.0) is False
    assert trim_values_match(10.0, None) is False
    assert trim_values_match(True, 1.0) is False
    assert trim_values_match(False, 0.0) is False
    assert trim_values_match("bad", 1.0) is False


def test_validate_cache_provenance_rejects_invalid_inputs() -> None:
    validate_cache_provenance("silver/p/s.parquet", 0)
    validate_cache_provenance("silver/p/s.parquet", 2)

    with pytest.raises(ValueError):
        validate_cache_provenance("", 1)
    with pytest.raises(ValueError):
        validate_cache_provenance(None, 1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        validate_cache_provenance("silver/p/s.parquet", True)
    with pytest.raises(ValueError):
        validate_cache_provenance("silver/p/s.parquet", False)
    with pytest.raises(ValueError):
        validate_cache_provenance("silver/p/s.parquet", 1.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        validate_cache_provenance("silver/p/s.parquet", "1")  # type: ignore[arg-type]


def test_cache_provenance_matches_strict_types_and_zero_version() -> None:
    assert cache_provenance_matches(
        "silver/p/s.parquet",
        0,
        silver_object_key="silver/p/s.parquet",
        etl_version=0,
    )
    assert not cache_provenance_matches(
        "silver/p/s.parquet",
        0,
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    assert not cache_provenance_matches(
        "silver/p/s.parquet",
        False,
        silver_object_key="silver/p/s.parquet",
        etl_version=0,
    )
    assert not cache_provenance_matches(
        "silver/p/s.parquet",
        True,
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    assert not cache_provenance_matches(
        "silver/p/s.parquet",
        1.0,
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    assert not cache_provenance_matches(
        "silver/p/s.parquet",
        None,
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    assert not cache_provenance_matches(
        None,
        None,
        silver_object_key=None,  # type: ignore[arg-type]
        etl_version=None,  # type: ignore[arg-type]
    )
    assert not cache_provenance_matches(
        "",
        1,
        silver_object_key="",
        etl_version=1,
    )


def test_lod_cache_provenance_roundtrip_and_rejections() -> None:
    payload = build_lod_cache_payload(
        SAMPLE_TUPLES,
        trim_start_s=10.0,
        trim_end_s=120.0,
        silver_object_key="silver/p/s_v1.parquet",
        etl_version=0,
    )
    assert (
        parse_lod_cache_payload(
            payload,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=0,
        )
        is not None
    )
    assert (
        extract_lod_feature_from_cache(
            payload,
            "medium",
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=0,
        )
        is not None
    )
    # Mismatch on silver_object_key only
    assert (
        parse_lod_cache_payload(
            payload,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v2.parquet",
            etl_version=0,
        )
        is None
    )
    # Mismatch on etl_version only
    assert (
        parse_lod_cache_payload(
            payload,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=1,
        )
        is None
    )
    # Preserved trim-window mismatch
    assert (
        parse_lod_cache_payload(
            payload,
            trim_start_s=15.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=0,
        )
        is None
    )
    # Legacy payload without provenance misses cleanly without crashing
    legacy = gzip.compress(
        json.dumps(
            {
                "v": LOD_CACHE_SCHEMA_VERSION,
                "trim_start_s": 10.0,
                "trim_end_s": 120.0,
                "lods": {},
            }
        ).encode("utf-8")
    )
    assert (
        parse_lod_cache_payload(
            legacy,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=0,
        )
        is None
    )


def test_chart_cache_provenance_roundtrip_and_rejections() -> None:
    payload = build_chart_cache_payload(
        SAMPLE_PROFILE,
        trim_start_s=10.0,
        trim_end_s=120.0,
        silver_object_key="silver/p/s_v1.parquet",
        etl_version=0,
    )
    parsed = parse_chart_cache_payload(
        payload,
        trim_start_s=10.0,
        trim_end_s=120.0,
        silver_object_key="silver/p/s_v1.parquet",
        etl_version=0,
    )
    assert parsed is not None
    assert len(parsed) == 2

    assert (
        parse_chart_cache_payload(
            payload,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v2.parquet",
            etl_version=0,
        )
        is None
    )
    assert (
        parse_chart_cache_payload(
            payload,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=1,
        )
        is None
    )
    assert (
        parse_chart_cache_payload(
            payload,
            trim_start_s=10.0,
            trim_end_s=130.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=0,
        )
        is None
    )
    legacy = gzip.compress(
        json.dumps(
            {
                "v": CHART_CACHE_SCHEMA_VERSION,
                "max_points": 800,
                "trim_start_s": 10.0,
                "trim_end_s": 120.0,
                "points": SAMPLE_PROFILE,
            }
        ).encode("utf-8")
    )
    assert (
        parse_chart_cache_payload(
            legacy,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=0,
        )
        is None
    )


def test_events_parquet_provenance_roundtrip_and_rejections() -> None:
    raw = serialize_stage_events_parquet_bytes(
        SAMPLE_BUNDLE,
        silver_object_key="silver/p/s_v1.parquet",
        etl_version=0,
    )
    parsed = parse_stage_events_parquet_bytes(
        raw,
        trim_start_s=10.0,
        trim_end_s=120.0,
        silver_object_key="silver/p/s_v1.parquet",
        etl_version=0,
    )
    assert parsed is not None
    assert parsed.stage_id == "stage-1"

    assert (
        parse_stage_events_parquet_bytes(
            raw,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v2.parquet",
            etl_version=0,
        )
        is None
    )
    assert (
        parse_stage_events_parquet_bytes(
            raw,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=1,
        )
        is None
    )
    assert (
        parse_stage_events_parquet_bytes(
            raw,
            trim_start_s=20.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=0,
        )
        is None
    )

    # Legacy parquet without provenance metadata misses cleanly
    table = pq.read_table(io.BytesIO(raw))
    legacy_table = table.replace_schema_metadata(
        {
            b"events_version": str(EVENTS_SIDECAR_VERSION).encode("utf-8"),
            b"trim_start_s": json.dumps(10.0).encode("utf-8"),
            b"trim_end_s": json.dumps(120.0).encode("utf-8"),
        }
    )
    buf = io.BytesIO()
    pq.write_table(legacy_table, buf, compression="zstd")
    assert (
        parse_stage_events_parquet_bytes(
            buf.getvalue(),
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=0,
        )
        is None
    )

    # Corrupt JSON in metadata misses cleanly
    corrupt_table = table.replace_schema_metadata(
        {
            b"events_version": str(EVENTS_SIDECAR_VERSION).encode("utf-8"),
            b"trim_start_s": json.dumps(10.0).encode("utf-8"),
            b"trim_end_s": json.dumps(120.0).encode("utf-8"),
            b"silver_object_key": b"{not-json",
            b"etl_version": b"0",
        }
    )
    corrupt_buf = io.BytesIO()
    pq.write_table(corrupt_table, corrupt_buf, compression="zstd")
    assert (
        parse_stage_events_parquet_bytes(
            corrupt_buf.getvalue(),
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=0,
        )
        is None
    )

    # Bool etl_version in metadata is rejected
    bool_table = table.replace_schema_metadata(
        {
            b"events_version": str(EVENTS_SIDECAR_VERSION).encode("utf-8"),
            b"trim_start_s": json.dumps(10.0).encode("utf-8"),
            b"trim_end_s": json.dumps(120.0).encode("utf-8"),
            b"silver_object_key": json.dumps("silver/p/s_v1.parquet").encode("utf-8"),
            b"etl_version": b"false",
        }
    )
    bool_buf = io.BytesIO()
    pq.write_table(bool_table, bool_buf, compression="zstd")
    assert (
        parse_stage_events_parquet_bytes(
            bool_buf.getvalue(),
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s_v1.parquet",
            etl_version=0,
        )
        is None
    )
    assert isinstance(table, pa.Table)
