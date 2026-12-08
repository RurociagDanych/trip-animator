from __future__ import annotations

import socket
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from sqlalchemy import select
from test_vault_sync import _fake_public_getaddrinfo, _make_strava_summary, _seed_strava_oauth
from trip_api.db import IngestJob, Project, Stage, VaultActivity
from trip_api.ingest import process_pending_ingest_jobs
from trip_api.reuse_preview import reuse_fingerprint
from trip_api.vault_sync import (
    PreparedStageVaultGeometry,
    mirror_stage_to_vault,
    upsert_strava_activity_to_vault,
)

if TYPE_CHECKING:
    from conftest import AppHarness, HarnessFactory

STRAVA_ID = 8801
ATHLETE = "777888"


def _streams(shift: float = 0.0) -> dict[str, Any]:
    return {
        "latlng": {"data": [[46.5 + shift, 11.8], [46.51 + shift, 11.81], [46.52 + shift, 11.82]]},
        "time": {"data": [0, 60, 120]},
        "altitude": {"data": [1000, 1010, 1020]},
    }


def _run_jobs(
    harness: AppHarness, summary: dict[str, Any], streams: dict[str, Any]
) -> dict[str, int]:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=streams if req.url.path.endswith("/streams") else summary)

    with harness.session_factory() as db:
        return process_pending_ingest_jobs(
            db,
            harness.store,
            harness.settings,
            http_client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
        )


def _queue(payload: dict[str, Any], harness: AppHarness) -> None:
    with harness.session_factory() as db:
        db.add(
            IngestJob(
                provider="strava",
                event_type="update",
                external_owner_id=ATHLETE,
                external_object_id=STRAVA_ID,
                status="queued",
                payload_json=payload,
            )
        )
        db.commit()


def _row(harness: AppHarness) -> VaultActivity:
    with harness.session_factory() as db:
        row = db.scalar(select(VaultActivity).where(VaultActivity.strava_activity_id == STRAVA_ID))
        assert row is not None
        return row


def _listed(harness: AppHarness, email: str, monkeypatch: pytest.MonkeyPatch) -> str:
    def forbid(key: str) -> bytes:
        raise AssertionError(f"Unexpected object read {key}")

    client, _ = harness.login_client(email)
    monkeypatch.setattr(harness.store, "get_bytes", forbid)
    items = client.get("/api/v1/vault/activities").json()["items"]
    assert len(items) == 1
    return str(items[0]["project_reuse_eligibility"])


def _summary() -> dict[str, Any]:
    return _make_strava_summary(
        STRAVA_ID,
        started_at_utc=datetime(2026, 6, 1, 8, tzinfo=UTC),
        points=[(46.5, 11.8), (46.52, 11.82)],
    )


def test_webhook_ingest_marks_the_track_verified_without_object_reads(
    make_harness: HarnessFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("write-webhook@example.com")
    _seed_strava_oauth(harness, user.id, athlete_id=ATHLETE)
    _queue({"object_type": "activity", "aspect_type": "create"}, harness)

    assert _run_jobs(harness, _summary(), _streams())["succeeded"] == 1

    row = _row(harness)
    assert row.reuse_verified_fingerprint == reuse_fingerprint(row)
    assert row.reuse_verified_at is not None
    assert row.reuse_verify_failed_at is None
    assert _listed(harness, user.email, monkeypatch) == "ready"


def test_library_enrichment_marks_the_track_verified_without_object_reads(
    make_harness: HarnessFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("write-enrich@example.com")
    _seed_strava_oauth(harness, user.id, athlete_id=ATHLETE)
    with harness.session_factory() as db:
        activity = upsert_strava_activity_to_vault(
            db, user_id=user.id, item=_summary(), now=datetime.now(UTC)
        ).vault_activity
        activity.reuse_verify_failed_at = datetime.now(UTC)
        activity_id = activity.id
        db.commit()
    _queue(
        {
            "kind": "library_enrichment",
            "object_type": "activity",
            "owner_user_id": str(user.id),
            "catalog_activity_id": str(activity_id),
        },
        harness,
    )

    assert _run_jobs(harness, _summary(), _streams())["succeeded"] == 1

    row = _row(harness)
    assert row.reuse_verified_fingerprint == reuse_fingerprint(row)
    assert row.reuse_verify_failed_at is None
    assert _listed(harness, user.email, monkeypatch) == "ready"


def test_rewriting_the_artifacts_marks_the_new_source_not_the_old_one(
    make_harness: HarnessFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("write-rewrite@example.com")
    _seed_strava_oauth(harness, user.id, athlete_id=ATHLETE)
    _queue({"object_type": "activity", "aspect_type": "create"}, harness)
    _run_jobs(harness, _summary(), _streams())
    first = _row(harness)

    _queue({"object_type": "activity", "aspect_type": "update"}, harness)
    assert _run_jobs(harness, _summary(), _streams(shift=0.01))["succeeded"] == 1

    second = _row(harness)
    assert second.source_sha256 != first.source_sha256
    assert second.reuse_verified_fingerprint == reuse_fingerprint(second)
    assert second.reuse_verified_fingerprint != first.reuse_verified_fingerprint
    assert _listed(harness, user.email, monkeypatch) == "ready"


def test_losing_gps_clears_the_artifacts_and_the_verification(
    make_harness: HarnessFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("write-clear@example.com")
    _seed_strava_oauth(harness, user.id, athlete_id=ATHLETE)
    _queue({"object_type": "activity", "aspect_type": "create"}, harness)
    _run_jobs(harness, _summary(), _streams())
    assert _row(harness).reuse_verified_fingerprint is not None

    _queue({"object_type": "activity", "aspect_type": "update"}, harness)
    assert _run_jobs(harness, {**_summary(), "start_latlng": []}, {})["succeeded"] == 1

    row = _row(harness)
    assert row.silver_object_key is None
    assert row.reuse_verified_fingerprint is None
    assert row.reuse_verified_at is None
    assert row.reuse_verify_failed_at is None


def test_stage_mirror_never_marks_a_standalone_verification(
    harness: AppHarness,
) -> None:
    user = harness.create_user("write-mirror@example.com")
    with harness.session_factory() as db:
        project_id = uuid.uuid4()
        db.add(Project(id=project_id, owner_user_id=user.id, title="Trip", settings_json={}))
        db.flush()
        stage = Stage(
            project_id=project_id,
            source_type="strava",
            source_format="strava",
            activity_type="cycling",
            external_source_id=str(STRAVA_ID),
            strava_activity_id=STRAVA_ID,
            name="Mirrored",
            stage_order=0,
            day_index=1,
            bronze_object_key=f"bronze/{project_id}/{STRAVA_ID}.json",
            silver_object_key=f"silver/{project_id}/{STRAVA_ID}.parquet",
            point_count=3,
            distance_m=1000.0,
        )
        db.add(stage)
        db.flush()
        mirrored = mirror_stage_to_vault(
            db,
            user_id=user.id,
            stage=stage,
            geometry=PreparedStageVaultGeometry(summary_polyline="abc", tiles_z14=frozenset()),
            recompute_new_tiles=False,
            now=datetime.now(UTC),
        )
        db.commit()
        assert mirrored.reuse_verified_fingerprint is None
        assert mirrored.silver_object_key is None
