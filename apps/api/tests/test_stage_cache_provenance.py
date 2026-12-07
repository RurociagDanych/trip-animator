from __future__ import annotations

import gzip
import io
import json
import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pyarrow.parquet as pq
import pytest
from trip_api import services
from trip_api.db import Stage
from trip_api.ingest import replay_one_stage
from trip_telemetry import (
    CHART_CACHE_SCHEMA_VERSION,
    EVENTS_SIDECAR_VERSION,
    LOD_CACHE_SCHEMA_VERSION,
    StageEventsBundle,
    StageGeoContext,
    SummitFeature,
    SummitNames,
    parse_chart_cache_payload,
    parse_lod_cache_payload,
    parse_stage_events_parquet_bytes,
    serialize_stage_events_parquet_bytes,
)

if TYPE_CHECKING:
    from conftest import AppHarness


def _make_gpx(
    *,
    name: str = "Provenance Stage",
    start_iso: str = "2023-05-01T08:00:00+00:00",
    lat0: float = 46.4550,
    lon0: float = 12.0350,
    dlat: float = 0.0010,
    dlon: float = 0.0007,
    ele0: float = 1980.0,
    dele: float = 10.0,
    point_count: int = 31,
    step_s: int = 10,
) -> bytes:
    start_dt = datetime.fromisoformat(start_iso)
    pts: list[str] = []
    for i in range(point_count):
        ts = (start_dt + timedelta(seconds=i * step_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
        pts.append(
            f'      <trkpt lat="{lat0 + i * dlat:.6f}" lon="{lon0 + i * dlon:.6f}">'
            f"<ele>{ele0 + i * dele:.1f}</ele><time>{ts}</time></trkpt>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<gpx version="1.1" creator="pytest" xmlns="http://www.topografix.com/GPX/1/1">\n'
        f"  <trk><name>{name}</name><type>cycling</type><trkseg>\n"
        + "\n".join(pts)
        + "\n  </trkseg></trk>\n</gpx>"
    ).encode("utf-8")


SAMPLE_GPX = _make_gpx()


def _upload_stage(
    harness: AppHarness,
    email: str,
    gpx: bytes = SAMPLE_GPX,
) -> tuple[Any, str, uuid.UUID, uuid.UUID]:
    harness.create_user(email)
    client, csrf = harness.login_client(email)
    proj_id = uuid.UUID(
        client.post(
            "/api/v1/projects",
            json={"title": "Provenance"},
            headers={"X-CSRF-Token": csrf},
        ).json()["id"]
    )
    stage_resp = client.post(
        f"/api/v1/projects/{proj_id}/gpx",
        files={"file": ("stage.gpx", gpx, "application/gpx+xml")},
        headers={"X-CSRF-Token": csrf},
    )
    assert stage_resp.status_code in (200, 201), stage_resp.text
    stage_id = uuid.UUID(stage_resp.json()["id"])
    return client, csrf, proj_id, stage_id


def _load_stage(harness: AppHarness, stage_id: uuid.UUID) -> Stage:
    with harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        db.expunge(stage)
        return stage


def _spy_silver_reads(
    monkeypatch: pytest.MonkeyPatch,
    harness: AppHarness,
    silver_key: str,
) -> list[str]:
    reads: list[str] = []
    real_get = harness.store.get_bytes
    real_materialize = services.materialize

    def _wrapped_get(key: str) -> bytes:
        if key == silver_key:
            reads.append(key)
        return real_get(key)

    def _wrapped_materialize(store: Any, key: str, dest: Any) -> Any:
        if key == silver_key:
            reads.append(key)
        return real_materialize(store, key, dest)

    monkeypatch.setattr(harness.store, "get_bytes", _wrapped_get)
    monkeypatch.setattr(services, "materialize", _wrapped_materialize)
    return reads


def _read_all_four_endpoints(client: Any, proj_id: uuid.UUID, stage_id: uuid.UUID) -> None:
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/geometry").status_code == 200
    assert client.get(f"/api/v1/projects/{proj_id}/stages/{stage_id}/geometry").status_code == 200
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/chart").status_code == 200
    assert client.get(f"/api/v1/projects/{proj_id}/analytics/highlights").status_code == 200
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/timeline").status_code == 200


def _assert_all_four_caches_have_provenance(
    harness: AppHarness,
    stage: Stage,
) -> None:
    lod_raw = harness.store.get_bytes(services.stage_lod_cache_key(stage.project_id, stage.id))
    assert (
        parse_lod_cache_payload(
            lod_raw,
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version,
        )
        is not None
    )

    chart_raw = harness.store.get_bytes(services.stage_chart_cache_key(stage.project_id, stage.id))
    assert (
        parse_chart_cache_payload(
            chart_raw,
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version,
        )
        is not None
    )

    events_raw = harness.store.get_bytes(
        services.stage_events_cache_key(stage.project_id, stage.id)
    )
    assert (
        parse_stage_events_parquet_bytes(
            events_raw,
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version,
        )
        is not None
    )

    timeline_raw = harness.store.get_bytes(
        services.stage_timeline_cache_key(stage.project_id, stage.id)
    )
    assert (
        services.parse_timeline_cache_payload(
            timeline_raw,
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version,
        )
        is not None
    )


def _strip_provenance_from_gz(raw_gz: bytes) -> bytes:
    payload = json.loads(gzip.decompress(raw_gz).decode("utf-8"))
    payload.pop("silver_object_key", None)
    payload.pop("etl_version", None)
    return gzip.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"))


def _strip_provenance_from_events_parquet(raw_parquet: bytes) -> bytes:
    table = pq.read_table(io.BytesIO(raw_parquet))
    meta = dict(table.schema.metadata or {})
    meta.pop(b"silver_object_key", None)
    meta.pop(b"etl_version", None)
    buf = io.BytesIO()
    pq.write_table(table.replace_schema_metadata(meta), buf, compression="zstd")
    return buf.getvalue()


def test_legacy_caches_without_provenance_miss_and_rebuild_cleanly(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _csrf, proj_id, stage_id = _upload_stage(harness, "legacy@example.test")
    _read_all_four_endpoints(client, proj_id, stage_id)
    stage = _load_stage(harness, stage_id)

    lod_key = services.stage_lod_cache_key(proj_id, stage_id)
    chart_key = services.stage_chart_cache_key(proj_id, stage_id)
    events_key = services.stage_events_cache_key(proj_id, stage_id)
    timeline_key = services.stage_timeline_cache_key(proj_id, stage_id)

    harness.store.put_bytes(lod_key, _strip_provenance_from_gz(harness.store.get_bytes(lod_key)))
    harness.store.put_bytes(
        chart_key, _strip_provenance_from_gz(harness.store.get_bytes(chart_key))
    )
    harness.store.put_bytes(
        events_key, _strip_provenance_from_events_parquet(harness.store.get_bytes(events_key))
    )
    harness.store.put_bytes(
        timeline_key, _strip_provenance_from_gz(harness.store.get_bytes(timeline_key))
    )

    reads = _spy_silver_reads(monkeypatch, harness, stage.silver_object_key)
    _read_all_four_endpoints(client, proj_id, stage_id)
    # All 4 legacy caches must miss and read Silver to rebuild (geometry endpoints share LOD).
    assert len(reads) == 4
    _assert_all_four_caches_have_provenance(harness, stage)

    reads.clear()
    _read_all_four_endpoints(client, proj_id, stage_id)
    assert reads == []


@pytest.mark.parametrize("mismatch_field", ["silver_object_key", "etl_version", "trim"])
def test_individual_provenance_and_trim_mismatches_trigger_rebuild_for_all_four_caches(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
    mismatch_field: str,
) -> None:
    client, _csrf, proj_id, stage_id = _upload_stage(
        harness, f"mismatch-{mismatch_field}@example.test"
    )
    _read_all_four_endpoints(client, proj_id, stage_id)
    stage = _load_stage(harness, stage_id)

    bad_silver = (
        "silver/other/stage.parquet"
        if mismatch_field == "silver_object_key"
        else stage.silver_object_key
    )
    bad_etl = stage.etl_version + 99 if mismatch_field == "etl_version" else stage.etl_version
    bad_trim_start = 5.0 if mismatch_field == "trim" else stage.trim_start_s

    lod_key = services.stage_lod_cache_key(proj_id, stage_id)
    chart_key = services.stage_chart_cache_key(proj_id, stage_id)
    events_key = services.stage_events_cache_key(proj_id, stage_id)
    timeline_key = services.stage_timeline_cache_key(proj_id, stage_id)

    for key, schema_v in (
        (lod_key, LOD_CACHE_SCHEMA_VERSION),
        (chart_key, CHART_CACHE_SCHEMA_VERSION),
        (timeline_key, services.TIMELINE_CACHE_SCHEMA_VERSION),
    ):
        payload = json.loads(gzip.decompress(harness.store.get_bytes(key)).decode("utf-8"))
        payload["v"] = schema_v
        payload["silver_object_key"] = bad_silver
        payload["etl_version"] = bad_etl
        payload["trim_start_s"] = bad_trim_start
        harness.store.put_bytes(
            key, gzip.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        )

    events_table = pq.read_table(io.BytesIO(harness.store.get_bytes(events_key)))
    events_table = events_table.replace_schema_metadata(
        {
            b"events_version": str(EVENTS_SIDECAR_VERSION).encode("utf-8"),
            b"silver_object_key": json.dumps(bad_silver).encode("utf-8"),
            b"etl_version": json.dumps(bad_etl).encode("utf-8"),
            b"trim_start_s": json.dumps(bad_trim_start).encode("utf-8"),
            b"trim_end_s": json.dumps(stage.trim_end_s).encode("utf-8"),
        }
    )
    buf = io.BytesIO()
    pq.write_table(events_table, buf, compression="zstd")
    harness.store.put_bytes(events_key, buf.getvalue())

    reads = _spy_silver_reads(monkeypatch, harness, stage.silver_object_key)
    _read_all_four_endpoints(client, proj_id, stage_id)
    assert len(reads) == 4
    _assert_all_four_caches_have_provenance(harness, stage)

    reads.clear()
    _read_all_four_endpoints(client, proj_id, stage_id)
    assert reads == []


def test_etl_version_zero_roundtrip_and_mismatch_against_one(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _csrf, proj_id, stage_id = _upload_stage(harness, "zero-ver@example.test")

    with harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        stage.etl_version = 0
        db.commit()

    stage0 = _load_stage(harness, stage_id)
    _read_all_four_endpoints(client, proj_id, stage_id)
    _assert_all_four_caches_have_provenance(harness, stage0)

    reads = _spy_silver_reads(monkeypatch, harness, stage0.silver_object_key)
    _read_all_four_endpoints(client, proj_id, stage_id)
    assert reads == []

    # Advancing stage.etl_version to 1 must invalidate all caches stamped with 0.
    with harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        stage.etl_version = 1
        db.commit()

    reads.clear()
    _read_all_four_endpoints(client, proj_id, stage_id)
    assert len(reads) == 4
    _assert_all_four_caches_have_provenance(harness, _load_stage(harness, stage_id))


def test_all_writers_stamp_provenance_accepted_with_zero_silver_reads(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Upload writer
    client, csrf, proj_id, stage_id = _upload_stage(harness, "writers@example.test")
    stage_uploaded = _load_stage(harness, stage_id)
    reads = _spy_silver_reads(monkeypatch, harness, stage_uploaded.silver_object_key)
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/geometry").status_code == 200
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/chart").status_code == 200
    assert client.get(f"/api/v1/projects/{proj_id}/analytics/highlights").status_code == 200
    assert reads == []
    monkeypatch.undo()

    # 2. Trim writer (trimmed geometry still queries KPIs from Silver, so verify LOD rebuild skipped
    # and chart/highlights/LOD-parse hit without rebuilding).
    trim_resp = client.patch(
        f"/api/v1/projects/{proj_id}/stages/{stage_id}",
        json={"trim_start_s": 30.0, "trim_end_s": 240.0},
        headers={"X-CSRF-Token": csrf},
    )
    assert trim_resp.status_code == 200, trim_resp.text
    stage_trimmed = _load_stage(harness, stage_id)
    lod_rebuilds: list[str] = []
    real_build_lod = services.build_lod_cache_from_parquet

    def _spy_lod(*args: Any, **kwargs: Any) -> bytes:
        lod_rebuilds.append("lod")
        return real_build_lod(*args, **kwargs)

    monkeypatch.setattr(services, "build_lod_cache_from_parquet", _spy_lod)
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/geometry").status_code == 200
    assert lod_rebuilds == []
    monkeypatch.undo()

    reads = _spy_silver_reads(monkeypatch, harness, stage_trimmed.silver_object_key)
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/chart").status_code == 200
    assert client.get(f"/api/v1/projects/{proj_id}/analytics/highlights").status_code == 200
    assert reads == []
    monkeypatch.undo()

    # 3. Split writer (part1 and part2)
    split_resp = client.post(
        f"/api/v1/projects/{proj_id}/stages/{stage_id}/split",
        json={"split_elapsed_s": 120.0},
        headers={"X-CSRF-Token": csrf},
    )
    assert split_resp.status_code == 200, split_resp.text
    part1_id = uuid.UUID(split_resp.json()["part1"]["id"])
    part2_id = uuid.UUID(split_resp.json()["part2"]["id"])
    for sid in (part1_id, part2_id):
        st = _load_stage(harness, sid)
        reads = _spy_silver_reads(monkeypatch, harness, st.silver_object_key)
        assert client.get(f"/api/v1/projects/{proj_id}/stages/{sid}/geometry").status_code == 200
        assert (
            client.get(f"/api/v1/projects/{proj_id}/telemetry/chart?stage_id={sid}").status_code
            == 200
        )
        assert reads == []
        monkeypatch.undo()
    p1 = _load_stage(harness, part1_id)
    p2 = _load_stage(harness, part2_id)
    p1_reads = _spy_silver_reads(monkeypatch, harness, p1.silver_object_key)
    assert client.get(f"/api/v1/projects/{proj_id}/analytics/highlights").status_code == 200
    assert p1_reads == []
    monkeypatch.undo()
    p2_reads = _spy_silver_reads(monkeypatch, harness, p2.silver_object_key)
    assert client.get(f"/api/v1/projects/{proj_id}/analytics/highlights").status_code == 200
    assert p2_reads == []
    monkeypatch.undo()

    # 4. Replay writer
    target_ver = p1.etl_version + 1
    with harness.session_factory() as db:
        res = replay_one_stage(db, harness.store, part1_id, target_etl_version=target_ver)
        assert res.outcome == "replayed", res
    p1_replayed = _load_stage(harness, part1_id)
    reads = _spy_silver_reads(monkeypatch, harness, p1_replayed.silver_object_key)
    assert client.get(f"/api/v1/projects/{proj_id}/stages/{part1_id}/geometry").status_code == 200
    assert (
        client.get(f"/api/v1/projects/{proj_id}/telemetry/chart?stage_id={part1_id}").status_code
        == 200
    )
    assert client.get(f"/api/v1/projects/{proj_id}/analytics/highlights").status_code == 200
    assert reads == []
    monkeypatch.undo()

    # 5. invalidate_or_rebuild_stage_lod_cache helper
    services.invalidate_or_rebuild_stage_lod_cache(harness.store, p1_replayed)
    reads = _spy_silver_reads(monkeypatch, harness, p1_replayed.silver_object_key)
    assert client.get(f"/api/v1/projects/{proj_id}/stages/{part1_id}/geometry").status_code == 200
    assert reads == []
    monkeypatch.undo()

    # 6. recompute_stage_trim_artifacts helper
    with harness.session_factory() as db:
        p1_row = db.get(Stage, part1_id)
        assert p1_row is not None
        lod_gz, chart_gz = services.recompute_stage_trim_artifacts(
            db,
            harness.store,
            p1_row,
            trim_start_s=None,
            trim_end_s=None,
        )
        services.persist_or_delete_stage_lod_cache(harness.store, p1_row, lod_gz)
        services.persist_or_delete_stage_chart_cache(harness.store, p1_row, chart_gz)
        db.commit()
    reads = _spy_silver_reads(monkeypatch, harness, p1_replayed.silver_object_key)
    assert client.get(f"/api/v1/projects/{proj_id}/stages/{part1_id}/geometry").status_code == 200
    assert (
        client.get(f"/api/v1/projects/{proj_id}/telemetry/chart?stage_id={part1_id}").status_code
        == 200
    )
    assert client.get(f"/api/v1/projects/{proj_id}/analytics/highlights").status_code == 200
    assert reads == []
    monkeypatch.undo()

    # 7. Library import lazy read populates provenance caches and hits on second read
    fresh_resp = client.post(
        f"/api/v1/projects/{proj_id}/gpx",
        files={"file": ("fresh.gpx", SAMPLE_GPX, "application/gpx+xml")},
        headers={"X-CSRF-Token": csrf},
    )
    assert fresh_resp.status_code in (200, 201), fresh_resp.text
    fresh_stage = _load_stage(harness, uuid.UUID(fresh_resp.json()["id"]))
    assert fresh_stage.vault_activity_id is not None
    activity_id = fresh_stage.vault_activity_id

    lib_resp = client.post(
        "/api/v1/library/projects",
        json={"title": "From Library", "activity_ids": [str(activity_id)]},
        headers={"X-CSRF-Token": csrf},
    )
    assert lib_resp.status_code == 201, lib_resp.text
    lib_proj_id = uuid.UUID(lib_resp.json()["project_id"])
    with harness.session_factory() as db:
        lib_stages = services.get_project_stages(db, lib_proj_id)
    assert len(lib_stages) == 1
    lib_stage = lib_stages[0]
    _read_all_four_endpoints(client, lib_proj_id, lib_stage.id)
    _assert_all_four_caches_have_provenance(harness, lib_stage)
    reads = _spy_silver_reads(monkeypatch, harness, lib_stage.silver_object_key)
    _read_all_four_endpoints(client, lib_proj_id, lib_stage.id)
    assert reads == []


def test_summit_names_monotonicity_respects_silver_provenance(
    harness: AppHarness,
) -> None:
    _client, _csrf, proj_id, stage_id = _upload_stage(harness, "summit-prov@example.test")
    stage = _load_stage(harness, stage_id)
    events_key = services.stage_events_cache_key(proj_id, stage_id)

    older_names = SummitNames.from_features(
        [SummitFeature(1, "Passo Giau", "pass", 46.4828, 12.0542, 2236.0)], "2026-11-23"
    )
    newer_names = SummitNames.from_features(
        [SummitFeature(1, "Passo Giau", "pass", 46.4828, 12.0542, 2236.0)], "2026-11-30"
    )

    # Plant an older-Silver sidecar with a NEWER summit_names_build_id: must be overwritten.
    stale_bundle = StageEventsBundle(
        stage_id=str(stage_id),
        trim_start_s=stage.trim_start_s,
        trim_end_s=stage.trim_end_s,
        summit_names_build_id="2026-11-30",
        climbs=[],
        splits=[],
        dwell_stops=[],
        peak_efforts=[],
        geo_context=StageGeoContext(stage_id=str(stage_id)),
    )
    harness.store.put_bytes(
        events_key,
        serialize_stage_events_parquet_bytes(
            stale_bundle,
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version - 1,
        ),
    )

    services.build_project_highlights(harness.store, proj_id, [stage], summit_names=older_names)
    rebuilt = parse_stage_events_parquet_bytes(
        harness.store.get_bytes(events_key),
        trim_start_s=stage.trim_start_s,
        trim_end_s=stage.trim_end_s,
        silver_object_key=stage.silver_object_key,
        etl_version=stage.etl_version,
    )
    assert rebuilt is not None
    assert rebuilt.summit_names_build_id == "2026-11-23"

    # Same-Silver newer summit_names_build_id is still preserved when an older reader runs.
    services.build_project_highlights(harness.store, proj_id, [stage], summit_names=newer_names)
    services.build_project_highlights(harness.store, proj_id, [stage], summit_names=older_names)
    preserved = parse_stage_events_parquet_bytes(
        harness.store.get_bytes(events_key),
        trim_start_s=stage.trim_start_s,
        trim_end_s=stage.trim_end_s,
        silver_object_key=stage.silver_object_key,
        etl_version=stage.etl_version,
    )
    assert preserved is not None
    assert preserved.summit_names_build_id == "2026-11-30"
