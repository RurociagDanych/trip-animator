from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest
from trip_api import summit_names as api_summit_names
from trip_api.db import RenderJob
from trip_api.routers import renders
from trip_api.routers.renders import _compute_content_hash
from trip_telemetry import (
    RenderSpecV2,
    SummitNamesLoader,
    SummitNamesPin,
    clear_summit_names_loaders,
)

if TYPE_CHECKING:
    from conftest import AppHarness, HarnessFactory

BASE = "https://trails.example.test/marked-trails"


def _write_names(path: Path, name: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.table(
            {
                "osm_id": pa.array([1], type=pa.int64()),
                "name": [name],
                "kind": ["pass"],
                "lat": [46.0],
                "lon": [10.0],
                "ele_m": pa.array([2100.0], type=pa.float64()),
            }
        ),
        path,
    )
    return path


class _TrailStore:
    """Trail store behind a mock transport; a test can publish a new build at any time."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.files: dict[str, bytes] = {}
        self.pointer: dict[str, object] | None = None

    def publish(self, build_id: str, name: str = "Colle Esempio") -> None:
        path = _write_names(self.tmp_path / "published" / build_id / "summit_names.parquet", name)
        data = path.read_bytes()
        self.files[f"builds/{build_id}/summit_names.parquet"] = data
        self.pointer = {
            "schema_version": 1,
            "current_build_id": build_id,
            "pmtiles_key": f"builds/{build_id}/marked-trails.pmtiles",
            "summit_names_key": f"builds/{build_id}/summit_names.parquet",
            "summit_names_size_bytes": len(data),
            "summit_names_sha256": hashlib.sha256(data).hexdigest(),
        }

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            key = str(request.url).removeprefix(BASE + "/")
            if key == "current.json" and self.pointer is not None:
                return httpx.Response(200, content=json.dumps(self.pointer).encode())
            if key in self.files:
                return httpx.Response(200, content=self.files[key])
            return httpx.Response(404)

        return httpx.MockTransport(handler)


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def trail_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[_TrailStore, SummitNamesLoader, _Clock]:
    clear_summit_names_loaders()
    store = _TrailStore(tmp_path)
    clock = _Clock()
    loader = SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=store.transport(),
        clock=clock,
        spawn=lambda task: task(),
    )
    monkeypatch.setattr(api_summit_names, "summit_names_loader", lambda *a, **k: loader)
    return store, loader, clock


def _make(make_harness: HarnessFactory) -> AppHarness:
    return make_harness(marked_trails_base_url=BASE, rate_limit_render_max=50)


class _Project:
    def __init__(self, h: AppHarness, sample_gpx: bytes) -> None:
        self.h = h
        h.create_user("names@example.com")
        self.client, csrf = h.login_client("names@example.com")
        self.headers = {"X-CSRF-Token": csrf}
        self.project_id = self.client.post(
            "/api/v1/projects", json={"title": "Names"}, headers=self.headers
        ).json()["id"]
        uploaded = self.client.post(
            f"/api/v1/projects/{self.project_id}/gpx",
            files={"file": ("stage.gpx", sample_gpx, "application/gpx+xml")},
            headers=self.headers,
        )
        assert uploaded.status_code == 201, uploaded.text

    def enqueue(self, spec: dict[str, Any], key: str) -> dict[str, Any]:
        response = self.client.post(
            f"/api/v1/projects/{self.project_id}/renders",
            json=spec,
            headers={**self.headers, "Idempotency-Key": key},
        )
        assert response.status_code == 202, response.text
        return dict(response.json())

    def quote(self, spec: dict[str, Any]) -> dict[str, Any]:
        response = self.client.post(f"/api/v1/projects/{self.project_id}/renders/quote", json=spec)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def job(self, job_id: str) -> RenderJob:
        with self.h.session_factory() as db:
            job = db.get(RenderJob, uuid.UUID(job_id))
            assert job is not None
            return job

    def finish(self, job_id: str) -> None:
        with self.h.session_factory() as db:
            job = db.get(RenderJob, uuid.UUID(job_id))
            assert job is not None
            out_key = f"outputs/{job.id}.mp4"
            self.h.store.put_bytes(out_key, b"fake-mp4-bytes")
            job.status = "succeeded"
            job.progress_pct = 100
            job.output_object_key = out_key
            job.expires_at = datetime.now(UTC) + timedelta(days=7)
            db.commit()


def test_enqueue_pins_the_summit_names_build_without_trail_types(
    make_harness: HarnessFactory,
    sample_gpx: bytes,
    trail_store: tuple[_TrailStore, SummitNamesLoader, _Clock],
) -> None:
    store, loader, _ = trail_store
    store.publish("2026-11-30")
    loader.warm()
    project = _Project(_make(make_harness), sample_gpx)

    job = project.job(project.enqueue({}, "names-pin-0001")["id"])

    pin = job.spec_json["summit_names_pin"]
    data = store.files["builds/2026-11-30/summit_names.parquet"]
    assert pin == {
        "build_id": "2026-11-30",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
    }
    assert "marked_trails_pin" not in job.spec_json


def test_a_new_build_changes_the_content_hash_so_a_finished_film_is_not_reused(
    make_harness: HarnessFactory,
    sample_gpx: bytes,
    trail_store: tuple[_TrailStore, SummitNamesLoader, _Clock],
) -> None:
    store, loader, clock = trail_store
    store.publish("2026-11-23")
    loader.warm()
    project = _Project(_make(make_harness), sample_gpx)
    first = project.enqueue({}, "names-reuse-0001")
    project.finish(first["id"])
    assert project.quote({})["cached"] is True

    store.publish("2026-11-30")
    clock.now += 601.0
    loader.current()
    assert project.quote({})["cached"] is False

    second = project.enqueue({}, "names-reuse-0002")
    assert project.job(second["id"]).spec_json["summit_names_pin"]["build_id"] == "2026-11-30"


def test_the_first_build_ever_also_changes_the_content_hash(
    make_harness: HarnessFactory,
    sample_gpx: bytes,
    trail_store: tuple[_TrailStore, SummitNamesLoader, _Clock],
) -> None:
    store, loader, clock = trail_store
    project = _Project(_make(make_harness), sample_gpx)
    first = project.enqueue({}, "names-first-0001")
    project.finish(first["id"])
    assert "summit_names_pin" not in project.job(first["id"]).spec_json
    assert project.quote({})["cached"] is True

    store.publish("2026-11-30")
    clock.now += 601.0
    loader.warm()
    assert project.quote({})["cached"] is False


def test_the_pin_is_the_build_the_editor_is_served(
    make_harness: HarnessFactory,
    sample_gpx: bytes,
    trail_store: tuple[_TrailStore, SummitNamesLoader, _Clock],
) -> None:
    store, loader, clock = trail_store
    store.publish("2026-11-23")
    loader.warm()
    project = _Project(_make(make_harness), sample_gpx)
    store.publish("2026-11-30")
    clock.now += 601.0
    spec_pin = project.job(project.enqueue({}, "names-editor-0001")["id"]).spec_json[
        "summit_names_pin"
    ]
    assert spec_pin["build_id"] == loader.current().build_id


def test_climb_callouts_off_means_no_pin_and_a_hash_independent_of_the_build(
    make_harness: HarnessFactory,
    sample_gpx: bytes,
    trail_store: tuple[_TrailStore, SummitNamesLoader, _Clock],
) -> None:
    store, loader, clock = trail_store
    store.publish("2026-11-23")
    loader.warm()
    project = _Project(_make(make_harness), sample_gpx)
    spec = {"show_climb_callouts": False}
    first = project.enqueue(spec, "names-off-0001")
    project.finish(first["id"])
    assert "summit_names_pin" not in project.job(first["id"]).spec_json

    store.publish("2026-11-30")
    clock.now += 601.0
    loader.current()
    assert project.quote(spec)["cached"] is True


def test_a_client_sent_summit_names_pin_is_replaced(
    make_harness: HarnessFactory,
    sample_gpx: bytes,
    trail_store: tuple[_TrailStore, SummitNamesLoader, _Clock],
) -> None:
    store, loader, _ = trail_store
    project = _Project(_make(make_harness), sample_gpx)
    forged = {"build_id": "2020-01-01", "sha256": "0" * 64, "size_bytes": 5}

    first = project.enqueue({"summit_names_pin": forged}, "names-forged-0001")
    assert "summit_names_pin" not in project.job(first["id"]).spec_json
    project.finish(first["id"])

    store.publish("2026-11-30")
    loader.warm()
    job = project.job(project.enqueue({"summit_names_pin": forged}, "names-forged-0002")["id"])
    assert job.spec_json["summit_names_pin"]["build_id"] == "2026-11-30"


def test_the_pin_is_read_before_the_credit_lock_is_taken(
    make_harness: HarnessFactory,
    sample_gpx: bytes,
    trail_store: tuple[_TrailStore, SummitNamesLoader, _Clock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, loader, _ = trail_store
    store.publish("2026-11-30")
    loader.warm()
    calls: list[str] = []
    real_pin, real_lock = renders.current_summit_names_pin, renders.lock_user_for_credit_update

    def pin_spy(settings: Any) -> Any:
        calls.append("pin")
        return real_pin(settings)

    def lock_spy(*args: Any, **kwargs: Any) -> Any:
        calls.append("lock")
        return real_lock(*args, **kwargs)

    monkeypatch.setattr(renders, "current_summit_names_pin", pin_spy)
    monkeypatch.setattr(renders, "lock_user_for_credit_update", lock_spy)

    _Project(_make(make_harness), sample_gpx).enqueue({}, "names-order-0001")

    assert calls == ["pin", "lock"]


def test_content_hash_includes_the_pin_only_with_climb_callouts() -> None:
    pin = SummitNamesPin(build_id="2026-11-30", sha256="a" * 64, size_bytes=10)
    other = SummitNamesPin(build_id="2026-12-07", sha256="b" * 64, size_bytes=10)
    on = RenderSpecV2()
    off = RenderSpecV2(show_climb_callouts=False)
    assert _compute_content_hash(on, [], [], summit_pin=pin) != _compute_content_hash(
        on, [], [], summit_pin=other
    )
    assert _compute_content_hash(on, [], [], summit_pin=pin) != _compute_content_hash(on, [], [])
    assert _compute_content_hash(off, [], [], summit_pin=pin) == _compute_content_hash(off, [], [])
