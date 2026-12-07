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
from trip_api.db import Project, Stage
from trip_api.schemas import TelemetryTimelinePointOut
from trip_telemetry import (
    CHART_CACHE_SCHEMA_VERSION,
    EVENTS_SIDECAR_VERSION,
    LOD_CACHE_SCHEMA_VERSION,
    parse_gpx_bytes,
)

if TYPE_CHECKING:
    from conftest import AppHarness


def _make_gpx(
    *,
    name: str = "QA Stage",
    start_iso: str = "2023-06-01T08:00:00+00:00",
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


def _plant_stale_caches(harness: AppHarness, stage: Stage) -> None:
    lod_key = services.stage_lod_cache_key(stage.project_id, stage.id)
    chart_key = services.stage_chart_cache_key(stage.project_id, stage.id)
    events_key = services.stage_events_cache_key(stage.project_id, stage.id)
    timeline_key = services.stage_timeline_cache_key(stage.project_id, stage.id)

    for key, schema_v in (
        (lod_key, LOD_CACHE_SCHEMA_VERSION),
        (chart_key, CHART_CACHE_SCHEMA_VERSION),
        (timeline_key, services.TIMELINE_CACHE_SCHEMA_VERSION),
    ):
        payload = json.loads(gzip.decompress(harness.store.get_bytes(key)).decode("utf-8"))
        payload["v"] = schema_v
        payload["silver_object_key"] = "silver/stale/other.parquet"
        payload["etl_version"] = stage.etl_version
        harness.store.put_bytes(
            key, gzip.compress(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        )

    events_table = pq.read_table(io.BytesIO(harness.store.get_bytes(events_key)))
    events_table = events_table.replace_schema_metadata(
        {
            b"events_version": str(EVENTS_SIDECAR_VERSION).encode("utf-8"),
            b"silver_object_key": json.dumps("silver/stale/other.parquet").encode("utf-8"),
            b"etl_version": json.dumps(stage.etl_version).encode("utf-8"),
            b"trim_start_s": json.dumps(stage.trim_start_s).encode("utf-8"),
            b"trim_end_s": json.dumps(stage.trim_end_s).encode("utf-8"),
        }
    )
    buf = io.BytesIO()
    pq.write_table(events_table, buf, compression="zstd")
    harness.store.put_bytes(events_key, buf.getvalue())


def test_timeline_cache_payload_rejects_malformed_provenance_and_corrupt_bytes() -> None:
    pts = [
        TelemetryTimelinePointOut(cum_dist_m=0.0, ts_ms=1_700_000_000_000),
        TelemetryTimelinePointOut(cum_dist_m=100.0, ts_ms=1_700_000_030_000),
    ]
    for bad_key, bad_ver in (
        ("", 1),
        ("   ", 1),
        (None, 1),
        ("silver/p/s.parquet", True),
        ("silver/p/s.parquet", 1.0),
    ):
        with pytest.raises(ValueError):
            services.build_timeline_cache_payload(
                pts,
                trim_start_s=None,
                trim_end_s=None,
                silver_object_key=bad_key,  # type: ignore[arg-type]
                etl_version=bad_ver,  # type: ignore[arg-type]
            )

    for corrupt in (b"", b"not-gzip", gzip.compress(b"{bad"), gzip.compress(b"[]")):
        assert (
            services.parse_timeline_cache_payload(
                corrupt,
                trim_start_s=None,
                trim_end_s=None,
                silver_object_key="silver/p/s.parquet",
                etl_version=1,
            )
            is None
        )

    for mutator in (
        lambda d: d.pop("silver_object_key"),
        lambda d: d.pop("etl_version"),
        lambda d: d.update({"silver_object_key": None}),
        lambda d: d.update({"silver_object_key": "   "}),
        lambda d: d.update({"etl_version": None}),
        lambda d: d.update({"etl_version": False}),
        lambda d: d.update({"etl_version": 1.0}),
        lambda d: d.update({"etl_version": "1"}),
    ):
        envelope: dict[str, Any] = {
            "v": services.TIMELINE_CACHE_SCHEMA_VERSION,
            "silver_object_key": "silver/p/s.parquet",
            "etl_version": 1,
            "trim_start_s": None,
            "trim_end_s": None,
            "points": [[0.0, 1_700_000_000_000]],
        }
        mutator(envelope)
        raw = gzip.compress(json.dumps(envelope).encode("utf-8"))
        assert (
            services.parse_timeline_cache_payload(
                raw,
                trim_start_s=None,
                trim_end_s=None,
                silver_object_key="silver/p/s.parquet",
                etl_version=1,
            )
            is None
        )


def test_share_and_heatmap_endpoints_validate_and_rebuild_stale_caches(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness.create_user("share-qa@example.test")
    client, csrf = harness.login_client("share-qa@example.test")
    proj_id = uuid.UUID(
        client.post(
            "/api/v1/projects",
            json={"title": "Shared Provenance"},
            headers={"X-CSRF-Token": csrf},
        ).json()["id"]
    )
    stage_resp = client.post(
        f"/api/v1/projects/{proj_id}/tracks",
        files={"file": ("stage.gpx", SAMPLE_GPX, "application/gpx+xml")},
        headers={"X-CSRF-Token": csrf},
    )
    assert stage_resp.status_code in (200, 201), stage_resp.text
    stage_id = uuid.UUID(stage_resp.json()["id"])

    share_resp = client.post(
        f"/api/v1/projects/{proj_id}/share",
        json={"enabled": True},
        headers={"X-CSRF-Token": csrf},
    )
    assert share_resp.status_code == 200, share_resp.text
    slug = share_resp.json()["share_slug"]

    assert client.get(f"/api/v1/share/{slug}/geometry").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/chart").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/timeline").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/analytics/highlights").status_code == 200

    with harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        db.expunge(stage)

    _plant_stale_caches(harness, stage)

    reads = _spy_silver_reads(monkeypatch, harness, stage.silver_object_key)
    assert client.get(f"/api/v1/share/{slug}/geometry").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/stages/{stage_id}/geometry").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/chart").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/timeline").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/analytics/highlights").status_code == 200
    assert len(reads) == 4

    reads.clear()
    assert client.get(f"/api/v1/share/{slug}/geometry").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/stages/{stage_id}/geometry").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/chart").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/timeline").status_code == 200
    assert client.get(f"/api/v1/share/{slug}/analytics/highlights").status_code == 200
    assert reads == []

    lod_key = services.stage_lod_cache_key(proj_id, stage_id)
    lod_payload = json.loads(gzip.decompress(harness.store.get_bytes(lod_key)).decode("utf-8"))
    lod_payload["etl_version"] = stage.etl_version + 5
    harness.store.put_bytes(
        lod_key, gzip.compress(json.dumps(lod_payload, separators=(",", ":")).encode("utf-8"))
    )

    reads.clear()
    assert client.get("/api/v1/analytics/heatmap").status_code == 200
    assert len(reads) == 1

    reads.clear()
    assert client.get("/api/v1/analytics/heatmap").status_code == 200
    assert reads == []


def test_strava_ingest_parsed_track_stamps_valid_provenance(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness.create_user("strava-qa@example.test")
    client, csrf = harness.login_client("strava-qa@example.test")
    proj_id = uuid.UUID(
        client.post(
            "/api/v1/projects",
            json={"title": "Strava Provenance"},
            headers={"X-CSRF-Token": csrf},
        ).json()["id"]
    )
    parsed = parse_gpx_bytes(SAMPLE_GPX)

    with harness.session_factory() as db:
        project = db.get(Project, proj_id)
        assert project is not None
        stage = services.ingest_parsed_track(
            db=db,
            store=harness.store,
            project=project,
            parsed=parsed,
            raw_bronze_bytes=SAMPLE_GPX,
            bronze_ext="gpx",
            bronze_content_type="application/gpx+xml",
            source_type="strava",
            stage_name="Strava Ride",
            day_index=1,
            strava_activity_id=987654321,
            auto_align_photos=False,
        )
        silver_key = stage.silver_object_key

    reads = _spy_silver_reads(monkeypatch, harness, silver_key)
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/geometry").status_code == 200
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/chart").status_code == 200
    assert client.get(f"/api/v1/projects/{proj_id}/analytics/highlights").status_code == 200
    assert reads == []
