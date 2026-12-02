from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from trip_api.routers.renders import _compute_content_hash
from trip_telemetry import RenderManifest, RenderSpecV2

if TYPE_CHECKING:
    from conftest import HarnessFactory


def _fake_stage() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.UUID(int=7),
        silver_object_key="silver/p/s.parquet",
        etl_version=2,
        bronze_sha256="cd",
        trim_start_s=None,
        trim_end_s=10.0,
        day_index=1,
        stage_order=0,
        activity_type="cycling",
        name="Stage 1",
    )


def _create_project(client: TestClient, csrf: str) -> str:
    response = client.post(
        "/api/v1/projects",
        json={"title": "Terrain Relief Overlays"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def test_content_hash_changes_deterministically_for_terrain_relief_toggles() -> None:
    stage = _fake_stage()
    combinations = [
        (False, False),
        (True, False),
        (False, True),
        (True, True),
    ]
    hashes: dict[tuple[bool, bool], str] = {}
    for show_contour_lines, show_hillshade in combinations:
        spec = RenderSpecV2(
            map_style="liberty",
            show_contour_lines=show_contour_lines,
            show_hillshade=show_hillshade,
        )
        first = _compute_content_hash(spec, [stage], [])  # type: ignore[arg-type]
        second = _compute_content_hash(spec, [stage], [])  # type: ignore[arg-type]
        assert first == second
        hashes[(show_contour_lines, show_hillshade)] = first

    assert len(set(hashes.values())) == 4


def test_content_hash_matches_normalized_legacy_topo_relief_hillshade() -> None:
    stage = _fake_stage()
    legacy_dict = RenderSpecV2.model_validate({"map_style": "topo-relief"})
    explicit_none = RenderSpecV2.model_validate(
        {"map_style": "topo-relief", "show_hillshade": None}
    )
    explicit_on = RenderSpecV2(map_style="topo-relief", show_hillshade=True)
    explicit_off = RenderSpecV2(map_style="topo-relief", show_hillshade=False)

    legacy_hash = _compute_content_hash(legacy_dict, [stage], [])  # type: ignore[arg-type]
    none_hash = _compute_content_hash(explicit_none, [stage], [])  # type: ignore[arg-type]
    on_hash = _compute_content_hash(explicit_on, [stage], [])  # type: ignore[arg-type]
    off_hash = _compute_content_hash(explicit_off, [stage], [])  # type: ignore[arg-type]

    assert legacy_hash == on_hash
    assert none_hash == on_hash
    assert off_hash != on_hash


@pytest.mark.parametrize(
    ("show_contour_lines", "show_hillshade"),
    [
        (False, False),
        (True, False),
        (False, True),
        (True, True),
    ],
)
def test_render_manifest_round_trips_terrain_relief_flags(
    show_contour_lines: bool,
    show_hillshade: bool,
) -> None:
    manifest = RenderManifest(
        job_id=str(uuid.uuid4()),
        project_id=str(uuid.uuid4()),
        project_title="Alpine Crossing",
        spec=RenderSpecV2(
            map_style="dark",
            show_contour_lines=show_contour_lines,
            show_hillshade=show_hillshade,
        ),
        width=1920,
        height=1080,
        fps=30,
        duration_s=20.0,
        total_frames=600,
        is_preview=False,
        stages=[],
    )

    dumped = manifest.model_dump(mode="json")
    assert dumped["spec"]["show_contour_lines"] is show_contour_lines
    assert dumped["spec"]["show_hillshade"] is show_hillshade

    from_dict = RenderManifest.model_validate(dumped)
    assert from_dict.spec.show_contour_lines is show_contour_lines
    assert from_dict.spec.show_hillshade is show_hillshade

    from_json = RenderManifest.model_validate_json(manifest.model_dump_json())
    assert from_json.spec.show_contour_lines is show_contour_lines
    assert from_json.spec.show_hillshade is show_hillshade


def test_project_settings_round_trip_terrain_relief_flags(
    make_harness: HarnessFactory,
) -> None:
    h = make_harness()
    h.create_user("relief-author@example.com")
    client, csrf = h.login_client("relief-author@example.com")
    project_id = _create_project(client, csrf)

    detail = client.get(f"/api/v1/projects/{project_id}").json()
    assert detail["settings"]["show_contour_lines"] is False
    assert detail["settings"]["show_hillshade"] is False

    patch = client.patch(
        f"/api/v1/projects/{project_id}",
        json={
            "revision": detail["revision"],
            "settings": {"show_contour_lines": True, "show_hillshade": True},
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert patch.status_code == 200, patch.text
    assert patch.json()["settings"]["show_contour_lines"] is True
    assert patch.json()["settings"]["show_hillshade"] is True

    reloaded = client.get(f"/api/v1/projects/{project_id}").json()
    assert reloaded["settings"]["show_contour_lines"] is True
    assert reloaded["settings"]["show_hillshade"] is True
