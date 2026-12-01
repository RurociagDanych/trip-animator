from __future__ import annotations

import hashlib
import importlib
import json
from dataclasses import fields
from datetime import date
from pathlib import Path

import httpx
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
from trip_marked_trails import publish
from trip_marked_trails.pipeline import BuildArtifact
from trip_marked_trails.summit_names import SUMMIT_NAMES_NAME, SUMMIT_SCHEMA
from trip_object_store import LocalObjectStore
from trip_telemetry import SUMMIT_NAMES_FILE, SummitNamesLoader, summit_names_key
from trip_telemetry import summit_names as telemetry_summit_names

telemetry_loader = importlib.import_module("trip_telemetry.summit_names_loader")
BASE = "https://trails.example.test/marked-trails"
POINTER_FIELDS = (
    "current_build_id",
    "summit_names_key",
    "summit_names_size_bytes",
    "summit_names_sha256",
)


def _write_names(path: Path) -> Path:
    table = pa.table(
        {
            "osm_id": pa.array([7, 8], type=pa.int64()),
            "name": ["Colle Esempio", "Passo Esempio"],
            "kind": ["pass", "peak"],
            "lat": pa.array([46.0, 46.1], type=pa.float64()),
            "lon": pa.array([10.0, 10.1], type=pa.float64()),
            "ele_m": pa.array([2100.0, None], type=pa.float64()),
        },
        schema=SUMMIT_SCHEMA,
    )
    pq.write_table(table, path)
    return path


def test_loader_and_publisher_agree_on_file_name_and_key() -> None:
    assert SUMMIT_NAMES_FILE == SUMMIT_NAMES_NAME
    for build_id in ("2026-11-30", "2026-11-30-2"):
        assert summit_names_key(build_id) == publish.build_summit_names_key(build_id)


def test_loader_reads_exactly_the_columns_the_publisher_writes() -> None:
    assert tuple(SUMMIT_SCHEMA.names) == telemetry_summit_names._REQUIRED_COLUMNS


def test_loader_and_publisher_agree_on_pointer_fields_and_version() -> None:
    assert telemetry_loader.POINTER_KEY == publish.POINTER_KEY
    assert telemetry_loader.POINTER_SCHEMA_VERSION == publish.POINTER_SCHEMA_VERSION
    published = {field.name for field in fields(publish.CurrentPointer)}
    assert set(POINTER_FIELDS) <= published


def test_a_published_build_is_loaded_with_its_size_and_checksum_verified(tmp_path: Path) -> None:
    store = LocalObjectStore(tmp_path / "trail-store")
    names_file = _write_names(tmp_path / "names.parquet")
    pmtiles = tmp_path / "marked-trails.pmtiles"
    pmtiles.write_bytes(b"pmtiles")
    pointer = publish.publish_build(
        store,
        region="europe/andorra",
        build_date=date(2026, 11, 30),
        artifact=BuildArtifact(
            pmtiles_path=pmtiles,
            osm_data_date="2026-11-20T00:00:00Z",
            marked_trail_count=1,
            summit_names_path=names_file,
        ),
        previous=None,
        size_budget_bytes=10_000,
    )
    raw = json.loads(store.get_bytes(publish.POINTER_KEY))
    assert raw["summit_names_size_bytes"] == names_file.stat().st_size
    assert raw["summit_names_sha256"] == hashlib.sha256(names_file.read_bytes()).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        key = str(request.url).removeprefix(BASE + "/")
        if not store.exists(key):
            return httpx.Response(404)
        return httpx.Response(200, content=store.get_bytes(key))

    loader = SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=httpx.MockTransport(handler),
        spawn=lambda task: task(),
    )
    names = loader.warm()

    assert names.build_id == pointer.current_build_id
    assert names.source_path is not None
    assert names.source_path.read_bytes() == names_file.read_bytes()
    pin = loader.current_pin()
    assert pin is not None
    assert pin.sha256 == pointer.summit_names_sha256
    assert pin.size_bytes == pointer.summit_names_size_bytes
