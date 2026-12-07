"""Exercise project creation and reuse through authenticated HTTP routes."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, date, datetime
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest
from sqlalchemy import select
from trip_api.db import Project, Stage, VaultActivity
from trip_api.vault_sync import (
    PreparedStageVaultGeometry,
    mirror_stage_to_vault,
    upsert_strava_activity_to_vault,
)
from trip_telemetry import build_silver_dataframe, parse_strava_streams, write_silver_parquet

if TYPE_CHECKING:
    from conftest import AppHarness


def _strava_artifacts(activity_id: int, name: str) -> tuple[bytes, bytes]:
    streams = {
        "latlng": {"data": [[1.0, 2.0], [1.001, 2.001], [1.002, 2.002]]},
        "time": {"data": [0, 60, 120]},
        "altitude": {"data": [100.0, 110.0, 120.0]},
    }
    started_at = datetime(2025, 1, 1, tzinfo=UTC)
    raw_bronze = json.dumps(
        {
            "activity": {
                "id": activity_id,
                "name": name,
                "start_date": started_at.isoformat().replace("+00:00", "Z"),
            },
            "streams": streams,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    parsed = parse_strava_streams(streams, start_date=started_at, name=name)
    frame, _ = build_silver_dataframe(parsed, trip_id="source", stage_id="source")
    output = BytesIO()
    frame.write_parquet(output)
    return raw_bronze, output.getvalue()


def _without_elevation(raw_silver: bytes) -> bytes:
    output = BytesIO()
    pl.read_parquet(BytesIO(raw_silver)).drop("elev_m").write_parquet(output)
    return output.getvalue()


def _assert_copied_silver_matches(
    copied_bytes: bytes,
    source_bytes: bytes,
    *,
    project_id: uuid.UUID,
    stage_id: uuid.UUID,
) -> None:
    copied = pq.read_table(BytesIO(copied_bytes))
    source = pq.read_table(BytesIO(source_bytes))
    assert copied.column_names == source.column_names
    assert copied.schema.metadata == source.schema.metadata
    assert copied.column("trip_id").to_pylist() == [str(project_id)] * source.num_rows
    assert copied.column("stage_id").to_pylist() == [str(stage_id)] * source.num_rows
    for col_name in source.column_names:
        if col_name not in {"trip_id", "stage_id"}:
            assert copied.column(col_name).equals(source.column(col_name))


def _seed_activity(
    harness: AppHarness,
    user_id: uuid.UUID,
    *,
    with_artifacts: bool = True,
) -> tuple[uuid.UUID, uuid.UUID]:
    activity_id = uuid.uuid4()
    stage_id = uuid.uuid4()
    strava_id = int(activity_id.int % 1_000_000_000)
    raw_bronze, raw_silver = _strava_artifacts(strava_id, "Library ride")
    bronze_key = f"bronze/pending/{activity_id}.json"
    silver_key = f"silver/pending/{activity_id}.parquet"

    with harness.session_factory() as db:
        activity = VaultActivity(
            id=activity_id,
            user_id=user_id,
            source_provider="strava",
            external_activity_id=str(activity_id),
            name="Library ride",
            activity_type="cycling",
            started_at=datetime(2025, 1, 1, tzinfo=UTC),
            local_date=date(2025, 1, 1),
            bronze_object_key=bronze_key,
            has_gps=True,
            tile_precision="full_stream",
        )
        project = Project(owner_user_id=user_id, title="Source project", settings_json={})
        db.add_all([activity, project])
        db.flush()
        bronze_key = f"bronze/{project.id}/{activity_id}.json"
        silver_key = f"silver/{project.id}/{activity_id}.parquet"
        if with_artifacts:
            harness.store.put_bytes(bronze_key, raw_bronze)
            harness.store.put_bytes(silver_key, raw_silver)
        activity.external_activity_id = str(strava_id)
        activity.strava_activity_id = strava_id
        activity.bronze_object_key = bronze_key
        activity.silver_object_key = silver_key
        activity.source_sha256 = hashlib.sha256(raw_bronze).hexdigest()
        stage = Stage(
            id=stage_id,
            project_id=project.id,
            source_type="strava",
            source_format="strava",
            bronze_sha256=hashlib.sha256(raw_bronze).hexdigest(),
            external_source_id=str(strava_id),
            strava_activity_id=strava_id,
            activity_type="cycling",
            vault_activity_id=activity_id,
            name="Library ride",
            stage_order=0,
            day_index=1,
            bronze_object_key=bronze_key,
            silver_object_key=silver_key,
            point_count=3,
            distance_m=1234.0,
            elevation_gain_m=20.0,
            elevation_loss_m=2.0,
            moving_seconds=300.0,
            elapsed_seconds=320.0,
            has_timestamps=True,
            warnings_json=[],
        )
        db.add(stage)
        db.flush()
        activity.source_stage_id = stage.id
        db.commit()
        source_project_id = project.id
    return activity_id, source_project_id


def _project_rows(harness: AppHarness, project_id: uuid.UUID) -> list[Stage]:
    with harness.session_factory() as db:
        return list(
            db.scalars(
                select(Stage).where(Stage.project_id == project_id).order_by(Stage.stage_order)
            ).all()
        )


def _seed_standalone_original(
    harness: AppHarness,
    user_id: uuid.UUID,
    *,
    variant: str | None = None,
) -> tuple[uuid.UUID, bytes, bytes]:
    activity_id = uuid.uuid4()
    strava_id = 92000 + activity_id.int % 1_000_000
    raw_bronze, raw_silver = _strava_artifacts(strava_id, "Standalone ride")
    if variant == "wrong_activity_identity":
        bronze = json.loads(raw_bronze)
        bronze["activity"]["id"] = strava_id + 1
        raw_bronze = json.dumps(bronze, separators=(",", ":"), sort_keys=True).encode()
    if variant == "corrupt_silver":
        raw_silver = b"not a parquet file"
    if variant == "incomplete_silver":
        raw_silver = _without_elevation(raw_silver)
    bronze_namespace = uuid.uuid4() if variant == "foreign_namespace" else activity_id
    silver_namespace = uuid.uuid4() if variant == "foreign_namespace" else activity_id
    bronze_key = f"bronze/{bronze_namespace}/original.json"
    silver_key = f"silver/{silver_namespace}/original.parquet"
    if variant != "missing_artifact":
        harness.store.put_bytes(bronze_key, raw_bronze)
    if variant not in {"missing_artifact", "missing_silver"}:
        harness.store.put_bytes(silver_key, raw_silver)
    with harness.session_factory() as db:
        activity = VaultActivity(
            id=activity_id,
            user_id=user_id,
            source_provider="strava",
            external_activity_id=str(strava_id),
            strava_activity_id=strava_id,
            name="Standalone ride",
            activity_type="cycling",
            started_at=datetime(2025, 1, 1, tzinfo=UTC),
            local_date=date(2025, 1, 1),
            bronze_object_key=bronze_key if variant != "missing_artifact" else None,
            silver_object_key=(
                silver_key if variant not in {"missing_artifact", "missing_silver"} else None
            ),
            source_sha256=(
                "0" * 64 if variant == "digest_mismatch" else hashlib.sha256(raw_bronze).hexdigest()
            ),
            has_gps=True,
            tile_precision="full_stream",
        )
        db.add(activity)
        db.commit()
    with harness.session_factory() as db:
        assert db.scalar(select(Project.id)) is None
        assert db.scalar(select(Stage.id)) is None
    return activity_id, raw_bronze, raw_silver


def _seed_unlinked_strava_original(
    harness: AppHarness,
    user_id: uuid.UUID,
    *,
    variant: str | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, bytes, bytes]:
    activity_id = 91002
    raw_bronze, raw_silver = _strava_artifacts(activity_id, "Provider original")
    bronze_payload = json.loads(raw_bronze)
    if variant == "bronze_identity_mismatch":
        bronze_payload["activity"]["id"] = activity_id + 1
    raw_bronze = json.dumps(bronze_payload, separators=(",", ":"), sort_keys=True).encode()
    if variant == "corrupt_silver":
        raw_silver = b"not a parquet file"
    if variant == "incomplete_silver":
        raw_silver = _without_elevation(raw_silver)

    backlink_owner_id = (
        harness.create_user(f"foreign-backlink-{uuid.uuid4()}@example.test").id
        if variant == "foreign_activity_backlink"
        else user_id
    )
    project_owner_id = uuid.uuid4() if variant == "foreign_owner" else user_id
    with harness.session_factory() as db:
        catalog = upsert_strava_activity_to_vault(
            db,
            user_id=user_id,
            item={"id": activity_id, "name": "Provider original", "type": "Ride"},
            now=datetime(2025, 1, 1, tzinfo=UTC),
        ).vault_activity
        if variant == "foreign_activity_backlink":
            backlink_activity = upsert_strava_activity_to_vault(
                db,
                user_id=backlink_owner_id,
                item={"id": activity_id, "name": "Other owner's same activity", "type": "Ride"},
                now=datetime(2025, 1, 1, tzinfo=UTC),
            ).vault_activity
            backlink_id = backlink_activity.id
        else:
            backlink_id = catalog.id if variant == "same_activity_backlink" else None
        if variant == "disconnected":
            catalog.disconnected_at = datetime(2025, 1, 2, tzinfo=UTC)
        project = Project(owner_user_id=project_owner_id, title="Legacy import", settings_json={})
        db.add(project)
        db.flush()
        namespace = uuid.uuid4() if variant == "foreign_namespace" else project.id
        bronze_key = f"bronze/{namespace}/{uuid.uuid4()}.json"
        silver_namespace = uuid.uuid4() if variant == "foreign_namespace" else namespace
        silver_key = f"silver/{silver_namespace}/{uuid.uuid4()}.parquet"
        harness.store.put_bytes(bronze_key, raw_bronze)
        harness.store.put_bytes(silver_key, raw_silver)
        source = Stage(
            project_id=project.id,
            source_type="strava",
            source_format="strava",
            bronze_sha256=hashlib.sha256(raw_bronze).hexdigest(),
            external_source_id=(
                str(activity_id + 1) if variant == "identity_mismatch" else str(activity_id)
            ),
            strava_activity_id=activity_id,
            vault_activity_id=backlink_id,
            activity_type="cycling",
            name="Provider original",
            stage_order=0,
            day_index=1,
            bronze_object_key=bronze_key,
            silver_object_key=silver_key,
            point_count=2,
            distance_m=500.0,
            trim_start_s=1.0 if variant == "trim_start" else None,
            trim_end_s=2.0 if variant == "trim_end" else None,
            warnings_json=(
                [{"code": "vault_canonical_excluded_split_segment"}]
                if variant == "split_warning"
                else []
            ),
        )
        if variant == "sha256_mismatch":
            source.bronze_sha256 = "0" * 64
        db.add(source)
        db.commit()
        return catalog.id, project.id, source.id, raw_bronze, raw_silver


def test_create_and_add_reuses_local_artifacts_without_mutating_canonical(
    harness: AppHarness,
) -> None:
    user = harness.create_user("library-owner@example.test")
    activity_id, source_project_id = _seed_activity(harness, user.id)
    client, csrf = harness.login_client(user.email)

    created = client.post(
        "/api/v1/library/projects",
        json={"title": "New trip", "activity_ids": [str(activity_id)]},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 201, created.text
    new_project_id = uuid.UUID(created.json()["project_id"])
    reused = _project_rows(harness, new_project_id)
    source = _project_rows(harness, source_project_id)[0]
    assert len(reused) == 1
    assert reused[0].id != source.id
    assert reused[0].project_id == new_project_id
    assert reused[0].vault_activity_id == activity_id
    assert reused[0].bronze_object_key != source.bronze_object_key
    assert reused[0].silver_object_key != source.silver_object_key
    assert harness.store.get_bytes(reused[0].bronze_object_key) == harness.store.get_bytes(
        source.bronze_object_key
    )
    _assert_copied_silver_matches(
        harness.store.get_bytes(reused[0].silver_object_key),
        harness.store.get_bytes(source.silver_object_key),
        project_id=new_project_id,
        stage_id=reused[0].id,
    )
    assert reused[0].trim_start_s is None and reused[0].trim_end_s is None

    added = client.post(
        f"/api/v1/library/projects/{source_project_id}/activities",
        json={"activity_ids": [str(activity_id)]},
        headers={"X-CSRF-Token": csrf},
    )
    assert added.status_code == 200, added.text
    stages = _project_rows(harness, source_project_id)
    assert [stage.stage_order for stage in stages] == [0, 1]
    assert stages[1].id != stages[0].id

    source_bronze = harness.store.get_bytes(source.bronze_object_key)
    source_silver = harness.store.get_bytes(source.silver_object_key)
    deleted = client.delete(
        f"/api/v1/projects/{new_project_id}/stages/{reused[0].id}",
        headers={"X-CSRF-Token": csrf},
    )
    assert deleted.status_code == 204, deleted.text
    assert harness.store.get_bytes(source.bronze_object_key) == source_bronze
    assert harness.store.get_bytes(source.silver_object_key) == source_silver

    with harness.session_factory() as db:
        canonical = db.get(VaultActivity, activity_id)
        assert canonical is not None
        assert canonical.source_stage_id == source.id
        assert canonical.distance_m == 0.0
        assert (
            len(list(db.scalars(select(VaultActivity).where(VaultActivity.user_id == user.id))))
            == 1
        )


def test_catalog_first_trusted_import_becomes_reusable_without_provider_calls(
    harness: AppHarness,
) -> None:
    user = harness.create_user("catalog-first-reuse@example.test")
    activity_id = 91001
    started_at = datetime(2025, 1, 1, tzinfo=UTC)
    raw_bronze, raw_silver = _strava_artifacts(activity_id, "Provider catalog name")

    with harness.session_factory() as db:
        catalog = upsert_strava_activity_to_vault(
            db,
            user_id=user.id,
            item={
                "id": activity_id,
                "name": "Provider catalog name",
                "type": "Ride",
                "start_date": started_at.isoformat().replace("+00:00", "Z"),
                "distance": 1234.0,
                "moving_time": 300,
                "elapsed_time": 320,
            },
            now=started_at,
        ).vault_activity
        assert catalog.source_stage_id is None
        project = Project(owner_user_id=user.id, title="Trusted import", settings_json={})
        db.add(project)
        db.flush()
        bronze_key = f"bronze/{project.id}/{uuid.uuid4()}.json"
        silver_key = f"silver/{project.id}/{uuid.uuid4()}.parquet"
        harness.store.put_bytes(bronze_key, raw_bronze)
        harness.store.put_bytes(silver_key, raw_silver)
        source = Stage(
            project_id=project.id,
            source_type="strava",
            source_format="strava",
            bronze_sha256=hashlib.sha256(raw_bronze).hexdigest(),
            external_source_id=str(activity_id),
            strava_activity_id=activity_id,
            activity_type="cycling",
            name="Edited project-stage name",
            stage_order=0,
            day_index=1,
            bronze_object_key=bronze_key,
            silver_object_key=silver_key,
            point_count=3,
            distance_m=1234.0,
            trim_start_s=None,
            trim_end_s=None,
            warnings_json=[],
        )
        db.add(source)
        db.flush()
        mirror_stage_to_vault(
            db,
            user_id=user.id,
            stage=source,
            geometry=PreparedStageVaultGeometry(summary_polyline=None, tiles_z14=frozenset()),
            trusted_provider_geometry=True,
            strava_activity_json={
                "id": activity_id,
                "name": "Provider catalog name",
                "type": "Ride",
                "start_date": started_at.isoformat().replace("+00:00", "Z"),
                "distance": 1234.0,
                "moving_time": 300,
                "elapsed_time": 320,
            },
        )
        source_project_id = project.id
        assert catalog.source_stage_id == source.id
        assert source.vault_activity_id == catalog.id
        db.commit()
        canonical_id = catalog.id

    client, csrf = harness.login_client(user.email)
    created = client.post(
        "/api/v1/library/projects",
        json={"title": "Catalog reuse", "activity_ids": [str(canonical_id)]},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 201, created.text
    created_project_id = uuid.UUID(created.json()["project_id"])

    appended = client.post(
        f"/api/v1/library/projects/{source_project_id}/activities",
        json={"activity_ids": [str(canonical_id)]},
        headers={"X-CSRF-Token": csrf},
    )
    assert appended.status_code == 200, appended.text

    source = _project_rows(harness, source_project_id)[0]
    created_stage = _project_rows(harness, created_project_id)[0]
    appended_stages = _project_rows(harness, source_project_id)
    appended_stage = appended_stages[-1]
    assert created_stage.id != source.id
    assert appended_stage.id != source.id
    assert created_stage.bronze_object_key != source.bronze_object_key
    assert appended_stage.bronze_object_key != source.bronze_object_key
    assert harness.store.get_bytes(created_stage.bronze_object_key) == raw_bronze
    _assert_copied_silver_matches(
        harness.store.get_bytes(appended_stage.silver_object_key),
        raw_silver,
        project_id=source_project_id,
        stage_id=appended_stage.id,
    )
    with harness.session_factory() as db:
        canonical = db.get(VaultActivity, canonical_id)
        assert canonical is not None
        assert canonical.source_stage_id == source.id
        assert canonical.name == "Provider catalog name"


@pytest.mark.parametrize("operation", ["create", "append"])
def test_reuse_recovers_unlinked_original_from_verified_provider_bronze(
    harness: AppHarness,
    operation: str,
) -> None:
    user = harness.create_user(f"recover-unlinked-{operation}@example.test")
    canonical_id, source_project_id, source_id, raw_bronze, raw_silver = (
        _seed_unlinked_strava_original(harness, user.id)
    )
    client, csrf = harness.login_client(user.email)
    if operation == "create":
        response = client.post(
            "/api/v1/library/projects",
            json={"title": "Recovered source", "activity_ids": [str(canonical_id)]},
            headers={"X-CSRF-Token": csrf},
        )
        assert response.status_code == 201, response.text
        target_project_id = uuid.UUID(response.json()["project_id"])
    else:
        response = client.post(
            f"/api/v1/library/projects/{source_project_id}/activities",
            json={"activity_ids": [str(canonical_id)]},
            headers={"X-CSRF-Token": csrf},
        )
        assert response.status_code == 200, response.text
        target_project_id = source_project_id

    source = next(
        stage for stage in _project_rows(harness, source_project_id) if stage.id == source_id
    )
    copied = next(
        stage for stage in _project_rows(harness, target_project_id) if stage.id != source_id
    )
    assert copied.id != source.id
    assert copied.vault_activity_id is None
    assert copied.bronze_object_key != source.bronze_object_key
    assert copied.silver_object_key != source.silver_object_key
    assert harness.store.get_bytes(copied.bronze_object_key) == raw_bronze
    _assert_copied_silver_matches(
        harness.store.get_bytes(copied.silver_object_key),
        raw_silver,
        project_id=target_project_id,
        stage_id=copied.id,
    )
    with harness.session_factory() as db:
        canonical = db.get(VaultActivity, canonical_id)
        assert canonical is not None
        assert canonical.source_stage_id == source_id
        recovered = db.get(Stage, canonical.source_stage_id)
        assert recovered is not None and recovered.project_id == source_project_id
        assert recovered.vault_activity_id == canonical_id


@pytest.mark.parametrize("operation", ["create", "append"])
def test_reuse_recovers_original_with_same_activity_backlink_and_missing_source_pointer(
    harness: AppHarness,
    operation: str,
) -> None:
    user = harness.create_user(f"recover-backlink-{operation}@example.test")
    canonical_id, source_project_id, source_id, raw_bronze, raw_silver = (
        _seed_unlinked_strava_original(harness, user.id, variant="same_activity_backlink")
    )
    with harness.session_factory() as db:
        canonical = db.get(VaultActivity, canonical_id)
        source = db.get(Stage, source_id)
        assert canonical is not None and canonical.source_stage_id is None
        assert source is not None and source.vault_activity_id == canonical_id

    client, csrf = harness.login_client(user.email)
    if operation == "create":
        response = client.post(
            "/api/v1/library/projects",
            json={"title": "Recovered backlink", "activity_ids": [str(canonical_id)]},
            headers={"X-CSRF-Token": csrf},
        )
        assert response.status_code == 201, response.text
        target_project_id = uuid.UUID(response.json()["project_id"])
    else:
        response = client.post(
            f"/api/v1/library/projects/{source_project_id}/activities",
            json={"activity_ids": [str(canonical_id)]},
            headers={"X-CSRF-Token": csrf},
        )
        assert response.status_code == 200, response.text
        target_project_id = source_project_id

    source = next(
        stage for stage in _project_rows(harness, source_project_id) if stage.id == source_id
    )
    copied = next(
        stage for stage in _project_rows(harness, target_project_id) if stage.id != source_id
    )
    assert source.vault_activity_id == canonical_id
    assert copied.vault_activity_id == canonical_id
    assert harness.store.get_bytes(copied.bronze_object_key) == raw_bronze
    _assert_copied_silver_matches(
        harness.store.get_bytes(copied.silver_object_key),
        raw_silver,
        project_id=target_project_id,
        stage_id=copied.id,
    )
    with harness.session_factory() as db:
        canonical = db.get(VaultActivity, canonical_id)
        assert canonical is not None and canonical.source_stage_id == source_id


@pytest.mark.parametrize("operation", ["create", "append"])
@pytest.mark.parametrize(
    ("variant", "status_code"),
    [
        ("identity_mismatch", 409),
        ("bronze_identity_mismatch", 409),
        ("sha256_mismatch", 409),
        ("foreign_owner", 409),
        ("trim_start", 409),
        ("trim_end", 409),
        ("split_warning", 409),
        ("foreign_namespace", 409),
        ("corrupt_silver", 409),
        ("incomplete_silver", 409),
        ("foreign_activity_backlink", 409),
        ("disconnected", 404),
    ],
)
def test_reuse_rejects_untrusted_unlinked_original_without_mutation(
    harness: AppHarness,
    operation: str,
    variant: str,
    status_code: int,
) -> None:
    user = harness.create_user(f"reject-{variant}-{operation}@example.test")
    canonical_id, source_project_id, source_id, raw_bronze, raw_silver = (
        _seed_unlinked_strava_original(harness, user.id, variant=variant)
    )
    client, csrf = harness.login_client(user.email)
    before_objects = {path for path in harness.store.root_dir.rglob("*") if path.is_file()}
    with harness.session_factory() as db:
        before_project_count = len(list(db.scalars(select(Project)).all()))
        before_stage_count = len(list(db.scalars(select(Stage)).all()))
        canonical_before = db.get(VaultActivity, canonical_id)
        assert canonical_before is not None
        canonical_snapshot = (
            canonical_before.name,
            canonical_before.distance_m,
            canonical_before.summary_polyline,
            canonical_before.tile_count_z14,
            canonical_before.source_stage_id,
        )

    if operation == "create":
        response = client.post(
            "/api/v1/library/projects",
            json={"title": f"Rejected {variant}", "activity_ids": [str(canonical_id)]},
            headers={"X-CSRF-Token": csrf},
        )
    else:
        response = client.post(
            f"/api/v1/library/projects/{source_project_id}/activities",
            json={"activity_ids": [str(canonical_id)]},
            headers={"X-CSRF-Token": csrf},
        )
    assert response.status_code == status_code, response.text
    assert {path for path in harness.store.root_dir.rglob("*") if path.is_file()} == before_objects
    with harness.session_factory() as db:
        assert len(list(db.scalars(select(Project)).all())) == before_project_count
        assert len(list(db.scalars(select(Stage)).all())) == before_stage_count
        canonical_after = db.get(VaultActivity, canonical_id)
        source_after = db.get(Stage, source_id)
        assert canonical_after is not None and source_after is not None
        assert (
            canonical_after.name,
            canonical_after.distance_m,
            canonical_after.summary_polyline,
            canonical_after.tile_count_z14,
            canonical_after.source_stage_id,
        ) == canonical_snapshot
        assert canonical_after.source_stage_id is None
        if variant == "foreign_activity_backlink":
            assert source_after.vault_activity_id is not None
            assert source_after.vault_activity_id != canonical_id
            foreign_backlink = db.get(VaultActivity, source_after.vault_activity_id)
            assert foreign_backlink is not None
            assert foreign_backlink.strava_activity_id == canonical_after.strava_activity_id
            assert foreign_backlink.user_id != user.id
        else:
            assert source_after.vault_activity_id is None
        assert (
            len(list(db.scalars(select(Stage).where(Stage.project_id == source_project_id)).all()))
            == 1
        )
    assert harness.store.get_bytes(source_after.bronze_object_key) == raw_bronze
    assert harness.store.get_bytes(source_after.silver_object_key) == raw_silver


def test_reuse_rejects_other_users_and_missing_source_artifacts(harness: AppHarness) -> None:
    owner = harness.create_user("library-owner-two@example.test")
    other = harness.create_user("library-other@example.test")
    activity_id, _ = _seed_activity(harness, owner.id)
    missing_id, _ = _seed_activity(harness, owner.id, with_artifacts=False)
    client, csrf = harness.login_client(other.email)

    foreign = client.post(
        "/api/v1/library/projects",
        json={"title": "No access", "activity_ids": [str(activity_id)]},
        headers={"X-CSRF-Token": csrf},
    )
    assert foreign.status_code == 404
    owner_client, owner_csrf = harness.login_client(owner.email)
    response = owner_client.post(
        "/api/v1/library/projects",
        json={"title": "Unavailable", "activity_ids": [str(missing_id)]},
        headers={"X-CSRF-Token": owner_csrf},
    )
    assert response.status_code == 409
    with harness.session_factory() as db:
        assert db.scalar(select(Project).where(Project.title == "Unavailable")) is None


def test_standalone_source_is_ready_and_reused_over_authenticated_http(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("standalone-ready@example.test")
    activity_id, raw_bronze, raw_silver = _seed_standalone_original(harness, user.id)
    client, csrf = harness.login_client(user.email)
    headers = {"X-CSRF-Token": csrf}

    def forbid_read(key: str) -> bytes:
        raise AssertionError(f"Catalog read object {key}")

    with monkeypatch.context() as context:
        context.setattr(harness.store, "get_bytes", forbid_read)
        listing = client.get("/api/v1/vault/activities")
    assert listing.status_code == 200, listing.text
    item = next(row for row in listing.json()["items"] if row["id"] == str(activity_id))
    assert item["project_reuse_eligibility"] == "waiting"
    status = client.post(
        "/api/v1/vault/activities/reuse-status",
        json={"activity_ids": [str(activity_id), str(uuid.uuid4())]},
        headers=headers,
    )
    assert status.status_code == 200, status.text
    assert status.json() == {"statuses": {str(activity_id): "ready"}}
    with monkeypatch.context() as context:
        context.setattr(harness.store, "get_bytes", forbid_read)
        assert (
            client.get("/api/v1/vault/activities").json()["items"][0]["project_reuse_eligibility"]
            == "ready"
        )
    detail = client.get(f"/api/v1/vault/activities/{activity_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["project_reuse_eligibility"] == "ready"

    _, target_id = _seed_activity(harness, user.id)
    before_rows = _project_rows(harness, target_id)
    created = client.post(
        "/api/v1/library/projects",
        json={"title": "Standalone copy", "activity_ids": [str(activity_id)]},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    created_project_id = uuid.UUID(created.json()["project_id"])
    created_stage = _project_rows(harness, created_project_id)[0]
    assert harness.store.get_bytes(created_stage.bronze_object_key) == raw_bronze
    _assert_copied_silver_matches(
        harness.store.get_bytes(created_stage.silver_object_key),
        raw_silver,
        project_id=created_project_id,
        stage_id=created_stage.id,
    )

    appended = client.post(
        f"/api/v1/library/projects/{target_id}/activities",
        json={"activity_ids": [str(activity_id)]},
        headers=headers,
    )
    assert appended.status_code == 200, appended.text
    after_rows = _project_rows(harness, target_id)
    assert len(after_rows) == len(before_rows) + 1
    assert after_rows[0].id == before_rows[0].id
    assert after_rows[0].name == before_rows[0].name
    assert after_rows[0].stage_order == before_rows[0].stage_order
    assert harness.store.get_bytes(after_rows[-1].bronze_object_key) == raw_bronze
    _assert_copied_silver_matches(
        harness.store.get_bytes(after_rows[-1].silver_object_key),
        raw_silver,
        project_id=target_id,
        stage_id=after_rows[-1].id,
    )
    with harness.session_factory() as db:
        source = db.get(VaultActivity, activity_id)
        assert source is not None and source.source_stage_id is None


def test_reuse_preview_is_owner_scoped_and_invalidated_by_source_changes(
    harness: AppHarness,
) -> None:
    owner = harness.create_user("preview-owner@example.test")
    stranger = harness.create_user("preview-stranger@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, owner.id)
    client, csrf = harness.login_client(owner.email)
    foreign_client, foreign_csrf = harness.login_client(stranger.email)
    endpoint = "/api/v1/vault/activities/reuse-status"
    body = {"activity_ids": [str(activity_id)]}
    headers = {"X-CSRF-Token": csrf}
    assert client.post(endpoint, json=body).status_code == 403
    assert client.post(endpoint, json=body, headers=headers).json() == {
        "statuses": {str(activity_id): "ready"}
    }
    assert foreign_client.post(
        endpoint, json=body, headers={"X-CSRF-Token": foreign_csrf}
    ).json() == {"statuses": {}}

    with harness.session_factory() as db:
        activity = db.get(VaultActivity, activity_id)
        assert activity is not None
        activity.source_sha256 = "a" * 64
        db.commit()

    assert (
        client.get("/api/v1/vault/activities").json()["items"][0]["project_reuse_eligibility"]
        == "waiting"
    )
    assert client.post(endpoint, json=body, headers=headers).json() == {
        "statuses": {str(activity_id): "unavailable"}
    }


@pytest.mark.parametrize(
    ("variant", "eligibility"),
    [
        ("corrupt_silver", "unavailable"),
        ("incomplete_silver", "unavailable"),
        ("wrong_activity_identity", "unavailable"),
        ("foreign_namespace", "unavailable"),
        ("digest_mismatch", "unavailable"),
        ("missing_artifact", "waiting"),
    ],
)
def test_standalone_source_readiness_and_reuse_reject_invalid_artifacts(
    harness: AppHarness,
    variant: str,
    eligibility: str,
) -> None:
    user = harness.create_user(f"standalone-{variant}@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id, variant=variant)
    client, csrf = harness.login_client(user.email)
    headers = {"X-CSRF-Token": csrf}
    status = client.post(
        "/api/v1/vault/activities/reuse-status",
        json={"activity_ids": [str(activity_id)]},
        headers=headers,
    )
    assert status.status_code == 200, status.text
    assert status.json() == {"statuses": {str(activity_id): eligibility}}
    detail = client.get(f"/api/v1/vault/activities/{activity_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["project_reuse_eligibility"] == eligibility

    _, target_id = _seed_activity(harness, user.id)
    before_objects = {path for path in harness.store.root_dir.rglob("*") if path.is_file()}
    with harness.session_factory() as db:
        project_count = len(list(db.scalars(select(Project.id)).all()))
        stage_count = len(list(db.scalars(select(Stage.id)).all()))
    created = client.post(
        "/api/v1/library/projects",
        json={"title": f"Rejected {variant}", "activity_ids": [str(activity_id)]},
        headers=headers,
    )
    assert created.status_code == 409, created.text
    appended = client.post(
        f"/api/v1/library/projects/{target_id}/activities",
        json={"activity_ids": [str(activity_id)]},
        headers=headers,
    )
    assert appended.status_code == 409, appended.text
    assert {path for path in harness.store.root_dir.rglob("*") if path.is_file()} == before_objects
    with harness.session_factory() as db:
        assert len(list(db.scalars(select(Project.id)).all())) == project_count
        assert len(list(db.scalars(select(Stage.id)).all())) == stage_count


def test_standalone_source_stage_keeps_the_track_bounding_box(harness: AppHarness) -> None:
    user = harness.create_user("standalone-bbox@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id)
    client, csrf = harness.login_client(user.email)

    created = client.post(
        "/api/v1/library/projects",
        json={"title": "Standalone bbox", "activity_ids": [str(activity_id)]},
        headers={"X-CSRF-Token": csrf},
    )

    assert created.status_code == 201, created.text
    stage = _project_rows(harness, uuid.UUID(created.json()["project_id"]))[0]
    assert (stage.min_lat, stage.max_lat) == (pytest.approx(1.0), pytest.approx(1.002))
    assert (stage.min_lon, stage.max_lon) == (pytest.approx(2.0), pytest.approx(2.002))


def test_library_import_rewrites_silver_stage_ids_and_preserves_geoparquet_metadata(
    harness: AppHarness,
    tmp_path: Path,
) -> None:
    user = harness.create_user("geoparquet-rewrite@example.test")
    standalone_id, standalone_bronze, _ = _seed_standalone_original(harness, user.id)
    standalone_payload = json.loads(standalone_bronze)
    standalone_parsed = parse_strava_streams(
        standalone_payload["streams"],
        start_date=standalone_payload["activity"]["start_date"],
        name="Standalone ride",
    )
    standalone_geo_df, _ = build_silver_dataframe(
        standalone_parsed,
        trip_id=str(standalone_id),
        stage_id="original",
    )
    standalone_geo_bytes = write_silver_parquet(
        standalone_geo_df, tmp_path / "standalone_geo.parquet"
    ).read_bytes()
    with harness.session_factory() as db:
        standalone_row = db.get(VaultActivity, standalone_id)
        assert standalone_row is not None and standalone_row.silver_object_key
        standalone_silver_key = standalone_row.silver_object_key
    harness.store.put_bytes(standalone_silver_key, standalone_geo_bytes)

    activity_id, source_project_id = _seed_activity(harness, user.id)
    source_stage = _project_rows(harness, source_project_id)[0]
    raw_bronze = harness.store.get_bytes(source_stage.bronze_object_key)
    bronze_payload = json.loads(raw_bronze)
    parsed = parse_strava_streams(
        bronze_payload["streams"],
        start_date=bronze_payload["activity"]["start_date"],
        name=source_stage.name,
    )
    geo_df, _ = build_silver_dataframe(
        parsed,
        trip_id=str(source_project_id),
        stage_id=str(source_stage.id),
    )
    source_geo_bytes = write_silver_parquet(geo_df, tmp_path / "source_geo.parquet").read_bytes()
    harness.store.put_bytes(source_stage.silver_object_key, source_geo_bytes)

    client, csrf = harness.login_client(user.email)
    headers = {"X-CSRF-Token": csrf}

    created = client.post(
        "/api/v1/library/projects",
        json={"title": "GeoParquet copy", "activity_ids": [str(activity_id)]},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    created_project_id = uuid.UUID(created.json()["project_id"])
    created_stage = _project_rows(harness, created_project_id)[0]
    created_silver = harness.store.get_bytes(created_stage.silver_object_key)
    _assert_copied_silver_matches(
        created_silver,
        source_geo_bytes,
        project_id=created_project_id,
        stage_id=created_stage.id,
    )
    created_pf = pq.ParquetFile(BytesIO(created_silver))
    assert created_pf.schema_arrow.metadata is not None
    assert b"geo" in created_pf.schema_arrow.metadata
    assert b"etl_version" in created_pf.schema_arrow.metadata
    assert created_pf.metadata.row_group(0).column(0).compression == "ZSTD"

    appended_same = client.post(
        f"/api/v1/library/projects/{source_project_id}/activities",
        json={"activity_ids": [str(activity_id)]},
        headers=headers,
    )
    assert appended_same.status_code == 200, appended_same.text
    same_project_stages = _project_rows(harness, source_project_id)
    assert len(same_project_stages) == 2
    appended_stage = same_project_stages[-1]
    assert appended_stage.id != source_stage.id
    appended_silver = harness.store.get_bytes(appended_stage.silver_object_key)
    _assert_copied_silver_matches(
        appended_silver,
        source_geo_bytes,
        project_id=source_project_id,
        stage_id=appended_stage.id,
    )
    appended_pf = pq.ParquetFile(BytesIO(appended_silver))
    assert appended_pf.schema_arrow.metadata is not None
    assert b"geo" in appended_pf.schema_arrow.metadata
    assert b"etl_version" in appended_pf.schema_arrow.metadata
    assert appended_pf.metadata.row_group(0).column(0).compression == "ZSTD"

    standalone_created = client.post(
        "/api/v1/library/projects",
        json={"title": "Standalone GeoParquet copy", "activity_ids": [str(standalone_id)]},
        headers=headers,
    )
    assert standalone_created.status_code == 201, standalone_created.text
    standalone_project_id = uuid.UUID(standalone_created.json()["project_id"])
    standalone_stage = _project_rows(harness, standalone_project_id)[0]
    standalone_copied_silver = harness.store.get_bytes(standalone_stage.silver_object_key)
    _assert_copied_silver_matches(
        standalone_copied_silver,
        standalone_geo_bytes,
        project_id=standalone_project_id,
        stage_id=standalone_stage.id,
    )
    standalone_pf = pq.ParquetFile(BytesIO(standalone_copied_silver))
    assert standalone_pf.schema_arrow.metadata is not None
    assert b"geo" in standalone_pf.schema_arrow.metadata
    assert b"etl_version" in standalone_pf.schema_arrow.metadata
    assert standalone_pf.metadata.row_group(0).column(0).compression == "ZSTD"

    assert harness.store.get_bytes(source_stage.silver_object_key) == source_geo_bytes
    assert harness.store.get_bytes(standalone_silver_key) == standalone_geo_bytes


def test_library_multi_activity_import_maps_rewrite_failure_to_409_without_partial_writes(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from trip_api.routers import library_projects as library_projects_mod

    user = harness.create_user("rewrite-fail-409@example.test")
    activity_1_id, _ = _seed_activity(harness, user.id)
    activity_2_id, _ = _seed_activity(harness, user.id)
    client, csrf = harness.login_client(user.email)

    before_objects = {path for path in harness.store.root_dir.rglob("*") if path.is_file()}
    with harness.session_factory() as db:
        before_projects = len(list(db.scalars(select(Project.id)).all()))
        before_stages = len(list(db.scalars(select(Stage.id)).all()))

    real_rewrite = library_projects_mod.rewrite_silver_parquet_ids
    rewrite_calls = 0

    def fail_second_rewrite(parquet_bytes: bytes, *, trip_id: str, stage_id: str) -> bytes:
        nonlocal rewrite_calls
        rewrite_calls += 1
        if rewrite_calls == 2:
            raise ValueError("Silver Parquet contains duplicate 'trip_id' columns")
        return real_rewrite(parquet_bytes, trip_id=trip_id, stage_id=stage_id)

    put_calls: list[str] = []
    real_put_bytes = harness.store.put_bytes

    def spy_put_bytes(
        key: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        put_calls.append(key)
        real_put_bytes(key, data, content_type=content_type)

    monkeypatch.setattr(library_projects_mod, "rewrite_silver_parquet_ids", fail_second_rewrite)
    monkeypatch.setattr(harness.store, "put_bytes", spy_put_bytes)

    response = client.post(
        "/api/v1/library/projects",
        json={
            "title": "Failing rewrite batch",
            "activity_ids": [str(activity_1_id), str(activity_2_id)],
        },
        headers={"X-CSRF-Token": csrf},
    )

    assert response.status_code == 409, response.text
    assert rewrite_calls == 2
    assert put_calls == []
    assert {path for path in harness.store.root_dir.rglob("*") if path.is_file()} == before_objects
    with harness.session_factory() as db:
        assert len(list(db.scalars(select(Project.id)).all())) == before_projects
        assert len(list(db.scalars(select(Stage.id)).all())) == before_stages
