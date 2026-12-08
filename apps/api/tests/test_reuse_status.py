from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select
from test_library_projects import _seed_activity, _seed_standalone_original
from trip_api.config import Settings
from trip_api.db import Project, VaultActivity
from trip_api.main import create_app

if TYPE_CHECKING:
    from conftest import AppHarness

STATUS_URL = "/api/v1/vault/activities/reuse-status"


def _forbid_reads(harness: AppHarness, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbid(key: str) -> bytes:
        raise AssertionError(f"Unexpected object read {key}")

    monkeypatch.setattr(harness.store, "get_bytes", forbid)


def _verify(harness: AppHarness, email: str, ids: list[uuid.UUID]) -> dict[str, str]:
    client, csrf = harness.login_client(email)
    response = client.post(
        STATUS_URL,
        json={"activity_ids": [str(i) for i in ids]},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200, response.text
    return dict(response.json()["statuses"])


def _row(harness: AppHarness, activity_id: uuid.UUID) -> VaultActivity:
    with harness.session_factory() as db:
        activity = db.get(VaultActivity, activity_id)
        assert activity is not None
        return activity


def _list_eligibility(client: Any, activity_id: uuid.UUID) -> str:
    items = client.get("/api/v1/vault/activities").json()["items"]
    return str(next(i for i in items if i["id"] == str(activity_id))["project_reuse_eligibility"])


def test_successful_verification_is_stored_on_the_activity(harness: AppHarness) -> None:
    user = harness.create_user("persist@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id)
    before = _row(harness, activity_id)
    assert before.reuse_verified_fingerprint is None
    assert before.reuse_verified_at is None

    assert _verify(harness, user.email, [activity_id]) == {str(activity_id): "ready"}

    after = _row(harness, activity_id)
    assert after.reuse_verified_fingerprint is not None
    assert len(after.reuse_verified_fingerprint) == 64
    assert after.reuse_verified_at is not None
    assert after.updated_at == before.updated_at


def test_failed_verification_stores_nothing(harness: AppHarness) -> None:
    user = harness.create_user("persist-fail@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id, variant="corrupt_silver")
    assert _verify(harness, user.email, [activity_id]) == {str(activity_id): "unavailable"}
    row = _row(harness, activity_id)
    assert row.reuse_verified_fingerprint is None
    assert row.reuse_verified_at is None


def test_stored_verification_survives_restart_and_skips_object_reads(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("restart@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id)
    assert _verify(harness, user.email, [activity_id]) == {str(activity_id): "ready"}

    restarted = create_app(
        harness.settings,
        engine=harness.engine,
        session_factory=harness.session_factory,
        object_store=harness.store,
    )
    harness.app = restarted
    _forbid_reads(harness, monkeypatch)
    client, csrf = harness.login_client(user.email)
    assert _list_eligibility(client, activity_id) == "ready"
    again = client.post(
        STATUS_URL, json={"activity_ids": [str(activity_id)]}, headers={"X-CSRF-Token": csrf}
    )
    assert again.json() == {"statuses": {str(activity_id): "ready"}}
    detail = client.get(f"/api/v1/vault/activities/{activity_id}")
    assert detail.json()["project_reuse_eligibility"] == "ready"


def test_unrelated_edits_keep_the_stored_verification(harness: AppHarness) -> None:
    user = harness.create_user("unrelated@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id)
    _verify(harness, user.email, [activity_id])
    with harness.session_factory() as db:
        activity = db.get(VaultActivity, activity_id)
        assert activity is not None
        activity.name = "Renamed ride"
        activity.updated_at = datetime.now(UTC) + timedelta(hours=1)
        db.commit()
    client, _ = harness.login_client(user.email)
    assert _list_eligibility(client, activity_id) == "ready"


@pytest.mark.parametrize(
    "field", ["source_sha256", "bronze_object_key", "silver_object_key", "strava_activity_id"]
)
def test_identity_change_invalidates_the_stored_verification(
    harness: AppHarness, field: str
) -> None:
    user = harness.create_user(f"identity-{field}@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id)
    _verify(harness, user.email, [activity_id])
    client, _ = harness.login_client(user.email)
    assert _list_eligibility(client, activity_id) == "ready"
    with harness.session_factory() as db:
        activity = db.get(VaultActivity, activity_id)
        assert activity is not None
        value = getattr(activity, field)
        setattr(activity, field, "f" * 64 if field == "source_sha256" else f"{value}1")
        db.commit()
    assert _list_eligibility(client, activity_id) == "waiting"


def test_stored_verification_expires_after_the_ttl(harness: AppHarness) -> None:
    user = harness.create_user("ttl@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id)
    _verify(harness, user.email, [activity_id])
    client, _ = harness.login_client(user.email)
    assert _list_eligibility(client, activity_id) == "ready"
    with harness.session_factory() as db:
        activity = db.get(VaultActivity, activity_id)
        assert activity is not None
        activity.reuse_verified_at = datetime.now(UTC) - timedelta(days=7, minutes=1)
        db.commit()
    assert _list_eligibility(client, activity_id) == "waiting"
    assert _verify(harness, user.email, [activity_id]) == {str(activity_id): "ready"}
    assert _list_eligibility(client, activity_id) == "ready"


def test_reuse_settings_have_documented_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("REUSE_PREVIEW_TTL_S", raising=False)
    monkeypatch.delenv("REUSE_STATUS_BUDGET_S", raising=False)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.reuse_preview_ttl_s == 604_800
    assert settings.reuse_status_budget_s == 5.0


def test_project_creation_still_verifies_originals_despite_stored_readiness(
    harness: AppHarness,
) -> None:
    user = harness.create_user("advisory@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id)
    client, csrf = harness.login_client(user.email)
    _verify(harness, user.email, [activity_id])
    assert _list_eligibility(client, activity_id) == "ready"
    row = _row(harness, activity_id)
    assert row.silver_object_key is not None
    harness.store.put_bytes(row.silver_object_key, b"not a parquet file")

    assert _list_eligibility(client, activity_id) == "ready"
    created = client.post(
        "/api/v1/library/projects",
        json={"title": "Must not exist", "activity_ids": [str(activity_id)]},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 409
    _, target_id = _seed_activity(harness, user.id)
    appended = client.post(
        f"/api/v1/library/projects/{target_id}/activities",
        json={"activity_ids": [str(activity_id)]},
        headers={"X-CSRF-Token": csrf},
    )
    assert appended.status_code == 409
    with harness.session_factory() as db:
        assert db.scalar(select(Project).where(Project.title == "Must not exist")) is None
