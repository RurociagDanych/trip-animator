from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from trip_api import gold_sync
from trip_api.routers import analytics

if TYPE_CHECKING:
    from conftest import HarnessFactory
    from fastapi.testclient import TestClient


_GPX = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<gpx version="1.1" creator="pytest" xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>'
    + "".join(
        f'<trkpt lat="{0.1 + i * 0.002:.5f}" lon="{0.2 + i * 0.002:.5f}"><ele>1000</ele>'
        f"<time>2001-06-01T08:0{i}:00Z</time></trkpt>"
        for i in range(5)
    )
    + "</trkseg></trk></gpx>"
).encode()


def _upload_stage(client: TestClient, csrf: str) -> None:
    headers = {"X-CSRF-Token": csrf}
    project = client.post("/api/v1/projects", json={"title": "Trip"}, headers=headers).json()
    response = client.post(
        f"/api/v1/projects/{project['id']}/gpx",
        files={"file": ("s.gpx", _GPX, "application/gpx+xml")},
        data={"activity_type": "cycling"},
        headers=headers,
    )
    assert response.status_code == 201, response.text


@pytest.mark.parametrize("path", ["/api/v1/analytics/career", "/api/v1/analytics/heatmap"])
def test_analytics_routes_resolve_gold_from_the_authenticated_user_only(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    path: str,
) -> None:
    harness = make_harness(gold_output_dir=str(tmp_path / "gold"))
    alice = harness.create_user("alice@example.com")
    bob = harness.create_user("bob@example.com")
    resolved: list[uuid.UUID] = []
    real = gold_sync.ensure_local_gold_duckdb

    def _recording(store: object, settings: object, user_id: uuid.UUID) -> Path:
        resolved.append(user_id)
        return real(store, settings, user_id)  # type: ignore[arg-type]

    monkeypatch.setattr(analytics, "ensure_local_gold_duckdb", _recording)

    alice_client, alice_csrf = harness.login_client("alice@example.com")
    _upload_stage(alice_client, alice_csrf)
    assert alice_client.get(path).status_code == 200
    assert resolved == [alice.id]

    bob_client, bob_csrf = harness.login_client("bob@example.com")
    _upload_stage(bob_client, bob_csrf)
    assert bob_client.get(path).status_code == 200
    assert resolved == [alice.id, bob.id]


def test_a_gold_file_of_another_user_is_never_read(
    make_harness: HarnessFactory, tmp_path: Path
) -> None:
    harness = make_harness(gold_output_dir=str(tmp_path / "gold"))
    alice = harness.create_user("alice@example.com")
    harness.create_user("bob@example.com")
    foreign = tmp_path / "gold" / "users" / str(alice.id)
    foreign.mkdir(parents=True)
    (foreign / "trip_analytics.duckdb").write_bytes(b"not a database")

    bob_client, bob_csrf = harness.login_client("bob@example.com")
    _upload_stage(bob_client, bob_csrf)
    response = bob_client.get("/api/v1/analytics/heatmap")

    assert response.status_code == 200
    assert response.json()["hex_cells"] == []
