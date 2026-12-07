from __future__ import annotations

import uuid
from typing import Any

from test_stage_cache_overlap import TRACK_A_GPX, TRACK_B_GPX, TRACK_B_START_MS
from trip_api import services
from trip_api.db import Stage
from trip_api.ingest import replay_one_stage
from trip_api.services import current_etl_version


def test_same_version_replay_vs_timeline_backfill(harness: Any, monkeypatch: Any) -> None:
    harness.create_user("probe@example.test")
    client, csrf = harness.login_client("probe@example.test")
    proj_id = client.post(
        "/api/v1/projects", json={"title": "p"}, headers={"X-CSRF-Token": csrf}
    ).json()["id"]
    stage_id = uuid.UUID(
        client.post(
            f"/api/v1/projects/{proj_id}/gpx",
            files={"file": ("a.gpx", TRACK_A_GPX, "application/gpx+xml")},
            headers={"X-CSRF-Token": csrf},
        ).json()["id"]
    )
    with harness.session_factory() as db:
        st = db.get(Stage, stage_id)
        assert st is not None
        st.bronze_sha256 = None
        old_silver_key = st.silver_object_key
        bronze_key = st.bronze_object_key
        ver = st.etl_version
        db.commit()
    assert ver == current_etl_version()

    key = services.stage_timeline_cache_key(uuid.UUID(proj_id), stage_id)
    real_put = harness.store.put_bytes
    fired = False

    def hook(k: str, data: bytes, *, content_type: str = "application/octet-stream") -> Any:
        nonlocal fired
        if k == key and not fired:
            fired = True
            real_put(bronze_key, TRACK_B_GPX, content_type="application/gpx+xml")
            with harness.session_factory() as rdb:
                res = replay_one_stage(rdb, harness.store, stage_id, target_etl_version=ver)
                assert res.outcome == "replayed", res
        return real_put(k, data, content_type=content_type)

    monkeypatch.setattr(harness.store, "put_bytes", hook)
    assert client.get(f"/api/v1/projects/{proj_id}/telemetry/timeline").status_code == 200
    assert fired
    monkeypatch.undo()

    pts = client.get(f"/api/v1/projects/{proj_id}/telemetry/timeline").json()["stages"][0]["points"]
    assert pts
    stale = [p for p in pts if p["ts_ms"] < TRACK_B_START_MS]
    assert not stale, f"{len(stale)} stale Track A points served"
    assert all(p["ts_ms"] >= TRACK_B_START_MS for p in pts)

    with harness.session_factory() as db:
        st = db.get(Stage, stage_id)
        assert st is not None
        new_silver_key = st.silver_object_key
        assert new_silver_key != old_silver_key
        assert st.etl_version == ver
        assert st.bronze_sha256 is not None

    assert not harness.store.exists(old_silver_key)
    assert harness.store.exists(new_silver_key)

    silver_reads: list[str] = []
    real_get = harness.store.get_bytes

    def track_get(k: str) -> bytes:
        if k.endswith(".parquet") and "_events" not in k:
            silver_reads.append(k)
        return real_get(k)

    monkeypatch.setattr(harness.store, "get_bytes", track_get)
    cached_pts = client.get(f"/api/v1/projects/{proj_id}/telemetry/timeline").json()["stages"][0][
        "points"
    ]
    assert cached_pts == pts
    assert silver_reads == []
