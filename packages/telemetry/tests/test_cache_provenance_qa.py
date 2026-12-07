from __future__ import annotations

import gzip
import io
import json
from typing import Any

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
    stage_id="stage-qa-1",
    trim_start_s=10.0,
    trim_end_s=120.0,
    climbs=[],
    splits=[],
    dwell_stops=[],
    peak_efforts=[],
    geo_context=StageGeoContext(stage_id="stage-qa-1"),
)


def test_trim_values_match_non_finite_and_container_inputs() -> None:
    assert trim_values_match(float("nan"), float("nan")) is False
    assert trim_values_match(float("nan"), 10.0) is False
    assert trim_values_match(10.0, float("nan")) is False
    assert trim_values_match(float("inf"), 10.0) is False
    assert trim_values_match(-float("inf"), 10.0) is False
    assert trim_values_match(float("inf"), -float("inf")) is False
    assert trim_values_match(float("inf"), float("inf")) is False
    assert trim_values_match(-float("inf"), -float("inf")) is False
    assert trim_values_match(1.0, True) is False
    assert trim_values_match(0.0, False) is False
    assert trim_values_match("10.0", 10.0) is False
    assert trim_values_match([10.0], 10.0) is False
    assert trim_values_match({"v": 10.0}, 10.0) is False
    assert trim_values_match("not-a-number", 10.0) is False


@pytest.mark.parametrize(
    ("silver_key", "etl_version"),
    [
        ("", 1),
        ("   ", 1),
        (None, 1),
        (123, 1),
        (["silver/p/s.parquet"], 1),
        ({"key": "silver/p/s.parquet"}, 1),
        ("silver/p/s.parquet", True),
        ("silver/p/s.parquet", False),
        ("silver/p/s.parquet", 1.0),
        ("silver/p/s.parquet", "1"),
        ("silver/p/s.parquet", None),
        ("silver/p/s.parquet", [1]),
        ("silver/p/s.parquet", {"v": 1}),
    ],
)
def test_builders_reject_invalid_provenance(silver_key: Any, etl_version: Any) -> None:
    with pytest.raises(ValueError):
        validate_cache_provenance(silver_key, etl_version)
    with pytest.raises(ValueError):
        build_lod_cache_payload(
            SAMPLE_TUPLES,
            silver_object_key=silver_key,
            etl_version=etl_version,
        )
    with pytest.raises(ValueError):
        build_chart_cache_payload(
            SAMPLE_PROFILE,
            silver_object_key=silver_key,
            etl_version=etl_version,
        )
    with pytest.raises(ValueError):
        serialize_stage_events_parquet_bytes(
            SAMPLE_BUNDLE,
            silver_object_key=silver_key,
            etl_version=etl_version,
        )


def test_cache_provenance_matches_rejects_malformed_expected_and_cached_values() -> None:
    assert cache_provenance_matches(
        "silver/p/s.parquet",
        -1,
        silver_object_key="silver/p/s.parquet",
        etl_version=-1,
    )
    assert not cache_provenance_matches(
        123,
        1,
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    assert not cache_provenance_matches(
        ["silver/p/s.parquet"],
        1,
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    assert not cache_provenance_matches(
        "silver/p/s.parquet",
        1,
        silver_object_key="silver/p/s.parquet",
        etl_version=True,
    )
    assert not cache_provenance_matches(
        "   ",
        1,
        silver_object_key="   ",
        etl_version=1,
    )
    assert not cache_provenance_matches(
        "   ",
        1,
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    assert not cache_provenance_matches(
        "silver/p/s.parquet",
        1,
        silver_object_key="   ",
        etl_version=1,
    )
    assert not cache_provenance_matches(
        "silver/p/s.parquet",
        1,
        silver_object_key="silver/p/s.parquet",
        etl_version=1.0,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.pop("silver_object_key"),
        lambda d: d.pop("etl_version"),
        lambda d: d.update({"silver_object_key": None}),
        lambda d: d.update({"etl_version": None}),
        lambda d: d.update({"silver_object_key": ""}),
        lambda d: d.update({"silver_object_key": "   "}),
        lambda d: d.update({"silver_object_key": 123}),
        lambda d: d.update({"silver_object_key": ["silver/p/s.parquet"]}),
        lambda d: d.update({"etl_version": True}),
        lambda d: d.update({"etl_version": False}),
        lambda d: d.update({"etl_version": 1.0}),
        lambda d: d.update({"etl_version": "1"}),
        lambda d: d.update({"etl_version": [1]}),
        lambda d: d.update({"etl_version": {"v": 1}}),
    ],
)
def test_lod_and_chart_parsers_reject_partial_null_and_wrong_type_provenance(
    mutator: Any,
) -> None:
    lod_base: dict[str, Any] = {
        "v": LOD_CACHE_SCHEMA_VERSION,
        "silver_object_key": "silver/p/s.parquet",
        "etl_version": 1,
        "trim_start_s": 10.0,
        "trim_end_s": 120.0,
        "lods": {},
    }
    mutator(lod_base)
    lod_raw = gzip.compress(json.dumps(lod_base).encode("utf-8"))
    assert (
        parse_lod_cache_payload(
            lod_raw,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s.parquet",
            etl_version=1,
        )
        is None
    )

    chart_base: dict[str, Any] = {
        "v": CHART_CACHE_SCHEMA_VERSION,
        "silver_object_key": "silver/p/s.parquet",
        "etl_version": 1,
        "max_points": 800,
        "trim_start_s": 10.0,
        "trim_end_s": 120.0,
        "points": SAMPLE_PROFILE,
    }
    mutator(chart_base)
    chart_raw = gzip.compress(json.dumps(chart_base).encode("utf-8"))
    assert (
        parse_chart_cache_payload(
            chart_raw,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s.parquet",
            etl_version=1,
        )
        is None
    )


@pytest.mark.parametrize(
    "corrupt_bytes",
    [
        b"",
        b"not-gzip",
        gzip.compress(b"{truncated-json"),
        gzip.compress(b"[]"),
        gzip.compress(b"\xff\xfe"),
    ],
)
def test_lod_chart_and_events_parsers_handle_corrupt_bytes_without_crashing(
    corrupt_bytes: bytes,
) -> None:
    assert (
        parse_lod_cache_payload(
            corrupt_bytes,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s.parquet",
            etl_version=1,
        )
        is None
    )
    assert (
        parse_chart_cache_payload(
            corrupt_bytes,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s.parquet",
            etl_version=1,
        )
        is None
    )
    assert (
        parse_stage_events_parquet_bytes(
            corrupt_bytes,
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s.parquet",
            etl_version=1,
        )
        is None
    )


@pytest.mark.parametrize(
    "meta_overrides",
    [
        {b"silver_object_key": None},
        {b"etl_version": None},
        {b"silver_object_key": b"null"},
        {b"etl_version": b"null"},
        {b"silver_object_key": b'""'},
        {b"silver_object_key": b'"   "'},
        {b"silver_object_key": b"123"},
        {b"silver_object_key": b"\xff\xfe"},
        {b"etl_version": b"\xff\xfe"},
        {b"etl_version": b"true"},
        {b"etl_version": b"1.0"},
        {b"etl_version": b'"1"'},
        {b"etl_version": b"[1]"},
        {b"etl_version": b"{bad-json"},
    ],
)
def test_events_parquet_rejects_corrupt_and_wrong_type_metadata(
    meta_overrides: dict[bytes, bytes | None],
) -> None:
    valid_raw = serialize_stage_events_parquet_bytes(
        SAMPLE_BUNDLE,
        silver_object_key="silver/p/s.parquet",
        etl_version=1,
    )
    table = pq.read_table(io.BytesIO(valid_raw))
    meta: dict[bytes, bytes] = {
        b"events_version": str(EVENTS_SIDECAR_VERSION).encode("utf-8"),
        b"silver_object_key": json.dumps("silver/p/s.parquet").encode("utf-8"),
        b"etl_version": json.dumps(1).encode("utf-8"),
        b"trim_start_s": json.dumps(10.0).encode("utf-8"),
        b"trim_end_s": json.dumps(120.0).encode("utf-8"),
    }
    for key, value in meta_overrides.items():
        if value is None:
            meta.pop(key, None)
        else:
            meta[key] = value
    buf = io.BytesIO()
    pq.write_table(table.replace_schema_metadata(meta), buf, compression="zstd")
    assert (
        parse_stage_events_parquet_bytes(
            buf.getvalue(),
            trim_start_s=10.0,
            trim_end_s=120.0,
            silver_object_key="silver/p/s.parquet",
            etl_version=1,
        )
        is None
    )
