from __future__ import annotations

import gzip
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from trip_api import services
from trip_api.db import Stage
from trip_api.ingest import replay_one_stage
from trip_api.routers import stages as stages_router
from trip_api.services import current_etl_version

if TYPE_CHECKING:
    from conftest import AppHarness


def _make_gpx(
    *,
    name: str,
    start_iso: str,
    lat0: float,
    lon0: float,
    dlat: float,
    dlon: float,
    ele0: float,
    dele: float,
    point_count: int = 31,
    step_s: int = 10,
) -> bytes:
    start_dt = datetime.fromisoformat(start_iso)
    pts: list[str] = []
    for i in range(point_count):
        ts = (start_dt + timedelta(seconds=i * step_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
        lat = lat0 + i * dlat
        lon = lon0 + i * dlon
        ele = ele0 + i * dele
        pts.append(
            f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}">'
            f"<ele>{ele:.1f}</ele><time>{ts}</time></trkpt>"
        )
    joined = "\n".join(pts)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<gpx version="1.1" creator="pytest" xmlns="http://www.topografix.com/GPX/1/1">\n'
        f"  <trk><name>{name}</name><type>cycling</type><trkseg>\n"
        f"{joined}\n"
        "  </trkseg></trk>\n"
        "</gpx>"
    ).encode()


TRACK_A_GPX = _make_gpx(
    name="Track A",
    start_iso="2020-01-01T08:00:00+00:00",
    lat0=10.0,
    lon0=20.0,
    dlat=0.0012,
    dlon=0.0002,
    ele0=100.0,
    dele=2.0,
)

TRACK_B_GPX = _make_gpx(
    name="Track B",
    start_iso="2022-06-15T10:00:00+00:00",
    lat0=45.0,
    lon0=7.0,
    dlat=0.0015,
    dlon=0.0003,
    ele0=1500.0,
    dele=20.0,
)

TRACK_B_START_MS = int(datetime(2022, 6, 15, 10, 0, tzinfo=UTC).timestamp() * 1000)


def _count_silver_reads(
    monkeypatch: pytest.MonkeyPatch,
    harness: AppHarness,
    silver_key: str,
) -> list[str]:
    reads: list[str] = []
    real_get = harness.store.get_bytes
    real_materialize = services.materialize

    def _spy_get(key: str) -> bytes:
        if key == silver_key:
            reads.append(key)
        return real_get(key)

    def _spy_materialize(store: Any, key: str, dest: Any) -> Any:
        if key == silver_key:
            reads.append(key)
        return real_materialize(store, key, dest)

    monkeypatch.setattr(harness.store, "get_bytes", _spy_get)
    monkeypatch.setattr(services, "materialize", _spy_materialize)
    return reads


def _extract_coords(geometry: dict[str, Any]) -> list[list[float]]:
    coords = geometry["coordinates"]
    if geometry["type"] == "MultiLineString":
        return [pt for segment in coords for pt in segment]
    return list(coords)


def _assert_all_reads_serve_track_b_and_then_hit_cache(
    monkeypatch: pytest.MonkeyPatch,
    harness: AppHarness,
    client: Any,
    project_id: str,
    stage_id: str,
    silver_key: str,
) -> None:
    geom_resp = client.get(f"/api/v1/projects/{project_id}/telemetry/geometry")
    assert geom_resp.status_code == 200, geom_resp.text
    geom_coords = _extract_coords(geom_resp.json()["features"][0]["geometry"])
    assert len(geom_coords) > 0
    assert all(44.0 <= pt[1] <= 46.0 for pt in geom_coords), geom_coords[:3]

    stage_geom_resp = client.get(f"/api/v1/projects/{project_id}/stages/{stage_id}/geometry")
    assert stage_geom_resp.status_code == 200, stage_geom_resp.text
    stage_coords = _extract_coords(stage_geom_resp.json()["geometry"])
    assert len(stage_coords) > 0
    assert all(44.0 <= pt[1] <= 46.0 for pt in stage_coords), stage_coords[:3]

    chart_resp = client.get(f"/api/v1/projects/{project_id}/telemetry/chart")
    assert chart_resp.status_code == 200, chart_resp.text
    chart_pts = chart_resp.json()["points"]
    assert len(chart_pts) > 0
    assert all(pt["elev_m"] >= 1400.0 for pt in chart_pts), chart_pts[:3]

    highlights_resp = client.get(f"/api/v1/projects/{project_id}/analytics/highlights")
    assert highlights_resp.status_code == 200, highlights_resp.text
    highlights = highlights_resp.json()
    climbs = highlights["climbs"]
    splits = highlights["splits"]
    assert len(splits) > 0
    assert any(c["elevation_gain_m"] >= 100.0 for c in climbs) or any(
        s["elevation_gain_m"] >= 80.0 for s in splits
    ), highlights

    timeline_resp = client.get(f"/api/v1/projects/{project_id}/telemetry/timeline")
    assert timeline_resp.status_code == 200, timeline_resp.text
    timeline_pts = timeline_resp.json()["stages"][0]["points"]
    assert len(timeline_pts) > 0
    assert all(pt["ts_ms"] >= TRACK_B_START_MS for pt in timeline_pts), timeline_pts[:3]

    lod_rebuilds: list[str] = []
    real_build_lod = services.build_lod_cache_from_parquet

    def _spy_lod(*args: Any, **kwargs: Any) -> bytes:
        lod_rebuilds.append("lod")
        return real_build_lod(*args, **kwargs)

    monkeypatch.setattr(services, "build_lod_cache_from_parquet", _spy_lod)
    assert client.get(f"/api/v1/projects/{project_id}/telemetry/geometry").status_code == 200
    assert (
        client.get(f"/api/v1/projects/{project_id}/stages/{stage_id}/geometry").status_code == 200
    )
    assert lod_rebuilds == []

    silver_reads = _count_silver_reads(monkeypatch, harness, silver_key)
    assert client.get(f"/api/v1/projects/{project_id}/telemetry/chart").status_code == 200
    assert client.get(f"/api/v1/projects/{project_id}/analytics/highlights").status_code == 200
    assert client.get(f"/api/v1/projects/{project_id}/telemetry/timeline").status_code == 200
    assert silver_reads == []


def test_trim_vs_silver_replay_overlap_serves_v2_silver(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness.create_user("overlap-trim@example.test")
    client, csrf = harness.login_client("overlap-trim@example.test")
    proj_id = client.post(
        "/api/v1/projects",
        json={"title": "Trim Replay Overlap"},
        headers={"X-CSRF-Token": csrf},
    ).json()["id"]
    stage_out = client.post(
        f"/api/v1/projects/{proj_id}/gpx",
        files={"file": ("track_a.gpx", TRACK_A_GPX, "application/gpx+xml")},
        headers={"X-CSRF-Token": csrf},
    ).json()
    stage_id = uuid.UUID(stage_out["id"])

    with harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        stage.etl_version = 1
        bronze_key = stage.bronze_object_key
        db.commit()

    # Warm timeline cache on v1 before trim so we can also plant a stale v1 timeline later.
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/timeline").status_code == 200

    real_persist_lod = stages_router.persist_or_delete_stage_lod_cache
    replayed = False

    def _hook_persist_lod(store: Any, stage_obj: Stage, payload_gz: bytes | None) -> None:
        nonlocal replayed
        if not replayed:
            replayed = True
            # Swap Bronze to Track B and replay to v2 right before trim writes its v1 caches.
            store.put_bytes(bronze_key, TRACK_B_GPX, content_type="application/gpx+xml")
            with harness.session_factory() as replay_db:
                res = replay_one_stage(
                    replay_db,
                    store,
                    stage_id,
                    target_etl_version=2,
                )
                assert res.outcome == "replayed", res
        real_persist_lod(store, stage_obj, payload_gz)

    monkeypatch.setattr(stages_router, "persist_or_delete_stage_lod_cache", _hook_persist_lod)

    patch_resp = client.patch(
        f"/api/v1/projects/{proj_id}/stages/{stage_id}",
        json={"trim_start_s": 60.0, "trim_end_s": 180.0},
        headers={"X-CSRF-Token": csrf},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert replayed is True

    with harness.session_factory() as db:
        stage_after = db.get(Stage, stage_id)
        assert stage_after is not None
        assert stage_after.etl_version == 2
        silver_key = stage_after.silver_object_key

    # Plant a stale v1 timeline cache matching the trimmed window after replay committed v2.
    stale_timeline_key = services.stage_timeline_cache_key(uuid.UUID(proj_id), stage_id)
    stale_points = [
        {"cum_dist_m": 0.0, "ts_ms": 1_577_865_660_000},
        {"cum_dist_m": 1000.0, "ts_ms": 1_577_865_780_000},
    ]
    stale_timeline_gz = gzip.compress(
        json.dumps(
            {
                "v": services.TIMELINE_CACHE_SCHEMA_VERSION,
                "trim_start_s": 60.0,
                "trim_end_s": 180.0,
                "silver_object_key": silver_key,
                "etl_version": 1,
                "points": stale_points,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    harness.store.put_bytes(stale_timeline_key, stale_timeline_gz, content_type="application/json")

    _assert_all_reads_serve_track_b_and_then_hit_cache(
        monkeypatch,
        harness,
        client,
        proj_id,
        str(stage_id),
        silver_key,
    )


def test_split_vs_silver_replay_overlap_serves_replayed_silver(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness.create_user("overlap-split@example.test")
    client, csrf = harness.login_client("overlap-split@example.test")
    proj_id = client.post(
        "/api/v1/projects",
        json={"title": "Split Replay Overlap"},
        headers={"X-CSRF-Token": csrf},
    ).json()["id"]
    stage_out = client.post(
        f"/api/v1/projects/{proj_id}/gpx",
        files={"file": ("track_a.gpx", TRACK_A_GPX, "application/gpx+xml")},
        headers={"X-CSRF-Token": csrf},
    ).json()
    stage_id = uuid.UUID(stage_out["id"])

    with harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        bronze_key = stage.bronze_object_key

    target_version = current_etl_version() + 1
    real_persist_lod = stages_router.persist_or_delete_stage_lod_cache
    replayed = False

    def _hook_persist_lod(store: Any, stage_obj: Stage, payload_gz: bytes | None) -> None:
        nonlocal replayed
        if not replayed and stage_obj.id == stage_id:
            replayed = True
            store.put_bytes(bronze_key, TRACK_B_GPX, content_type="application/gpx+xml")
            with harness.session_factory() as replay_db:
                res = replay_one_stage(
                    replay_db,
                    store,
                    stage_id,
                    target_etl_version=target_version,
                )
                assert res.outcome == "replayed", res
        real_persist_lod(store, stage_obj, payload_gz)

    monkeypatch.setattr(stages_router, "persist_or_delete_stage_lod_cache", _hook_persist_lod)

    split_resp = client.post(
        f"/api/v1/projects/{proj_id}/stages/{stage_id}/split",
        json={"split_elapsed_s": 180.0},
        headers={"X-CSRF-Token": csrf},
    )
    assert split_resp.status_code == 200, split_resp.text
    assert replayed is True

    with harness.session_factory() as db:
        part1 = db.get(Stage, stage_id)
        assert part1 is not None
        assert part1.etl_version == target_version
        silver_key = part1.silver_object_key

    geom_resp = client.get(f"/api/v1/projects/{proj_id}/stages/{stage_id}/geometry")
    assert geom_resp.status_code == 200, geom_resp.text
    coords = _extract_coords(geom_resp.json()["geometry"])
    assert len(coords) > 0
    assert all(44.0 <= pt[1] <= 46.0 for pt in coords), coords[:3]

    chart_resp = client.get(f"/api/v1/projects/{proj_id}/telemetry/chart?stage_id={stage_id}")
    assert chart_resp.status_code == 200, chart_resp.text
    chart_pts = chart_resp.json()["points"]
    assert all(pt["elev_m"] >= 1400.0 for pt in chart_pts), chart_pts[:3]

    timeline_resp = client.get(f"/api/v1/projects/{proj_id}/telemetry/timeline?stage_id={stage_id}")
    assert timeline_resp.status_code == 200, timeline_resp.text
    timeline_pts = timeline_resp.json()["stages"][0]["points"]
    assert all(pt["ts_ms"] >= TRACK_B_START_MS for pt in timeline_pts), timeline_pts[:3]

    highlights_resp = client.get(f"/api/v1/projects/{proj_id}/analytics/highlights")
    assert highlights_resp.status_code == 200, highlights_resp.text
    highlights = highlights_resp.json()
    p1_climbs = [c for c in highlights["climbs"] if c["stage_id"] == str(stage_id)]
    p1_splits = [s for s in highlights["splits"] if s["stage_id"] == str(stage_id)]
    assert any(c["elevation_gain_m"] >= 100.0 for c in p1_climbs) or any(
        s["elevation_gain_m"] >= 80.0 for s in p1_splits
    ), highlights

    silver_reads = _count_silver_reads(monkeypatch, harness, silver_key)
    assert client.get(f"/api/v1/projects/{proj_id}/stages/{stage_id}/geometry").status_code == 200
    assert (
        client.get(f"/api/v1/projects/{proj_id}/telemetry/chart?stage_id={stage_id}").status_code
        == 200
    )
    assert (
        client.get(f"/api/v1/projects/{proj_id}/telemetry/timeline?stage_id={stage_id}").status_code
        == 200
    )
    assert client.get(f"/api/v1/projects/{proj_id}/analytics/highlights").status_code == 200
    assert silver_reads == []


def test_stale_timeline_backfill_vs_replay_serves_v2(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness.create_user("overlap-timeline@example.test")
    client, csrf = harness.login_client("overlap-timeline@example.test")
    proj_id = client.post(
        "/api/v1/projects",
        json={"title": "Timeline Backfill Replay"},
        headers={"X-CSRF-Token": csrf},
    ).json()["id"]
    stage_out = client.post(
        f"/api/v1/projects/{proj_id}/gpx",
        files={"file": ("track_a.gpx", TRACK_A_GPX, "application/gpx+xml")},
        headers={"X-CSRF-Token": csrf},
    ).json()
    stage_id = uuid.UUID(stage_out["id"])

    with harness.session_factory() as db:
        stage = db.get(Stage, stage_id)
        assert stage is not None
        stage.etl_version = 1
        bronze_key = stage.bronze_object_key
        db.commit()

    timeline_cache_key = services.stage_timeline_cache_key(uuid.UUID(proj_id), stage_id)
    real_put = harness.store.put_bytes
    replayed = False

    def _hook_put(key: str, data: bytes, *, content_type: str = "application/octet-stream") -> Any:
        nonlocal replayed
        if key == timeline_cache_key and not replayed:
            replayed = True
            # Replay commits v2 and deletes timeline cache right before the v1 reader writes it.
            real_put(bronze_key, TRACK_B_GPX, content_type="application/gpx+xml")
            with harness.session_factory() as replay_db:
                res = replay_one_stage(
                    replay_db,
                    harness.store,
                    stage_id,
                    target_etl_version=2,
                )
                assert res.outcome == "replayed", res
        return real_put(key, data, content_type=content_type)

    monkeypatch.setattr(harness.store, "put_bytes", _hook_put)

    # First read snapshots v1, triggers replay to v2, then finishes writing stale v1 timeline cache.
    first_resp = client.get(f"/api/v1/projects/{proj_id}/telemetry/timeline")
    assert first_resp.status_code == 200, first_resp.text
    assert replayed is True

    monkeypatch.undo()

    with harness.session_factory() as db:
        stage_after = db.get(Stage, stage_id)
        assert stage_after is not None
        assert stage_after.etl_version == 2
        silver_key = stage_after.silver_object_key

    second_resp = client.get(f"/api/v1/projects/{proj_id}/telemetry/timeline")
    assert second_resp.status_code == 200, second_resp.text
    second_pts = second_resp.json()["stages"][0]["points"]
    assert len(second_pts) > 0
    assert all(pt["ts_ms"] >= TRACK_B_START_MS for pt in second_pts), second_pts[:3]

    silver_reads = _count_silver_reads(monkeypatch, harness, silver_key)
    third_resp = client.get(f"/api/v1/projects/{proj_id}/telemetry/timeline")
    assert third_resp.status_code == 200, third_resp.text
    assert silver_reads == []
