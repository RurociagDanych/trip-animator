from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import trip_api.services as services
from trip_api.db import Stage
from trip_api.services import stage_events_cache_key
from trip_telemetry import (
    SummitFeature,
    SummitNames,
    parse_stage_events_parquet_bytes,
)

if TYPE_CHECKING:
    from conftest import AppHarness

GPX = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<gpx version="1.1" creator="pytest" xmlns="http://www.topografix.com/GPX/1/1">\n'
    b"<trk><name>Long Pass</name><type>cycling</type><trkseg>\n"
    + b"\n".join(
        f'<trkpt lat="{0.1 + i * 0.001:.4f}" lon="{0.2 + i * 0.001:.4f}">'
        f"<ele>{1000 + i * 20}</ele><time>2001-06-01T08:0{i}:00Z</time></trkpt>".encode()
        for i in range(8)
    )
    + b"\n</trkseg></trk>\n</gpx>"
)


def test_split_while_names_are_pending_drops_the_old_events_sidecar(
    harness: AppHarness, monkeypatch
) -> None:
    build_a = SummitNames.from_features(
        [SummitFeature(1, "X", "pass", 50.0, 50.0, None)], "2026-11-23"
    )
    monkeypatch.setattr(services, "current_summit_names", lambda *a, **k: build_a)
    harness.create_user("o@example.com")
    client, csrf = harness.login_client("o@example.com")
    headers = {"X-CSRF-Token": csrf}
    pid = client.post("/api/v1/projects", json={"title": "T"}, headers=headers).json()["id"]
    stage = client.post(
        f"/api/v1/projects/{pid}/gpx",
        files={"file": ("s.gpx", GPX, "application/gpx+xml")},
        data={"day_index": "1", "name": "S"},
        headers=headers,
    ).json()
    key = stage_events_cache_key(uuid.UUID(pid), uuid.UUID(stage["id"]))
    stale = harness.store.get_bytes(key)
    with harness.session_factory() as db:
        stage_row = db.get(Stage, uuid.UUID(stage["id"]))
        assert stage_row is not None
        silver_key = stage_row.silver_object_key
        etl_ver = stage_row.etl_version
    assert parse_stage_events_parquet_bytes(
        stale,
        trim_start_s=None,
        trim_end_s=None,
        summit_names=build_a,
        silver_object_key=silver_key,
        etl_version=etl_ver,
    )

    monkeypatch.setattr(
        services, "current_summit_names", lambda *a, **k: SummitNames.empty(pending=True)
    )
    response = client.post(
        f"/api/v1/projects/{pid}/stages/{stage['id']}/split",
        json={"split_distance_m": 300.0},
        headers=headers,
    )

    assert response.status_code == 200, response.text
    part2_id = response.json()["part2"]["id"]
    assert not harness.store.exists(key)
    assert not harness.store.exists(stage_events_cache_key(uuid.UUID(pid), uuid.UUID(part2_id)))
