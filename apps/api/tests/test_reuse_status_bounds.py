from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from test_library_projects import _seed_standalone_original, _strava_artifacts
from test_reuse_status import _row, _verify
from trip_api.db import VaultActivity
from trip_api.routers import library_projects

if TYPE_CHECKING:
    from conftest import AppHarness


def test_time_budget_returns_unchecked_activities_as_waiting(
    make_harness: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = make_harness(reuse_status_budget_s=5.0)
    user = harness.create_user("budget@example.test")
    ids = [_seed_standalone_original(harness, user.id)[0] for _ in range(4)]
    now = [0.0]
    original = library_projects._standalone_original

    def slow(store: Any, activity: VaultActivity) -> Any:
        now[0] += 2.0
        return original(store, activity)

    monkeypatch.setattr(library_projects, "_standalone_original", slow)
    monkeypatch.setattr(library_projects, "monotonic", lambda: now[0])

    statuses = _verify(harness, user.email, ids)

    assert [statuses[str(i)] for i in ids].count("ready") == 3
    assert [statuses[str(i)] for i in ids].count("waiting") == 1
    verified = [i for i in ids if _row(harness, i).reuse_verified_at is not None]
    assert sorted(verified) == sorted(i for i in ids if statuses[str(i)] == "ready")


def test_no_database_transaction_is_open_during_object_reads(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("txn@example.test")
    ids = [_seed_standalone_original(harness, user.id)[0] for _ in range(2)]
    sessions: list[Any] = []
    real_factory = harness.session_factory

    def tracking_factory() -> Any:
        session = real_factory()
        sessions.append(session)
        return session

    harness.app.state.session_factory = tracking_factory
    real_get = harness.store.get_bytes
    reads: list[str] = []

    def checked_get(key: str) -> bytes:
        reads.append(key)
        assert sessions
        assert not any(s.in_transaction() for s in sessions), "transaction open during I/O"
        return real_get(key)

    monkeypatch.setattr(harness.store, "get_bytes", checked_get)

    assert set(_verify(harness, user.email, ids).values()) == {"ready"}
    assert len(reads) == 4


def test_source_changed_during_verification_is_not_marked_verified(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("race@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id)
    original = library_projects._standalone_original

    def verify_then_change(store: Any, activity: VaultActivity) -> Any:
        result = original(store, activity)
        with harness.session_factory() as db:
            row = db.get(VaultActivity, activity_id)
            assert row is not None
            row.source_sha256 = "e" * 64
            db.commit()
        return result

    monkeypatch.setattr(library_projects, "_standalone_original", verify_then_change)

    _verify(harness, user.email, [activity_id])

    assert _row(harness, activity_id).reuse_verified_at is None


def test_permanently_failing_items_do_not_starve_the_rest(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("starve@example.test")
    ids = [_seed_standalone_original(harness, user.id)[0] for _ in range(6)]
    for failing in ids[:3]:
        key = _row(harness, failing).silver_object_key
        assert key is not None
        harness.store.put_bytes(key, b"not a parquet file")
    now = [0.0]
    original = library_projects._standalone_original

    def slow(store: Any, activity: VaultActivity) -> Any:
        now[0] += 2.0
        return original(store, activity)

    monkeypatch.setattr(library_projects, "_standalone_original", slow)
    monkeypatch.setattr(library_projects, "monotonic", lambda: now[0])

    for _ in range(2):
        now[0] = 0.0
        statuses = _verify(harness, user.email, ids)

    assert [statuses[str(i)] for i in ids[3:]] == ["ready"] * 3
    assert {statuses[str(i)] for i in ids[:3]} <= {"unavailable", "waiting"}


def test_failed_verification_is_recorded_and_cleared_by_a_later_success(
    harness: AppHarness,
) -> None:
    user = harness.create_user("failed-at@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id, variant="corrupt_silver")
    assert _verify(harness, user.email, [activity_id]) == {str(activity_id): "unavailable"}
    failed = _row(harness, activity_id)
    assert failed.reuse_verify_failed_at is not None
    assert failed.reuse_verified_fingerprint is None
    key = failed.silver_object_key
    assert key is not None
    assert failed.strava_activity_id is not None
    harness.store.put_bytes(key, _strava_artifacts(failed.strava_activity_id, "Standalone ride")[1])

    assert _verify(harness, user.email, [activity_id]) == {str(activity_id): "ready"}
    fixed = _row(harness, activity_id)
    assert fixed.reuse_verify_failed_at is None
    assert fixed.reuse_verified_fingerprint is not None


def test_previously_failed_items_are_tried_after_untried_ones(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("failed-order@example.test")
    ids = sorted(_seed_standalone_original(harness, user.id)[0] for _ in range(4))
    with harness.session_factory() as db:
        for failed_id in ids[:3]:
            row = db.get(VaultActivity, failed_id)
            assert row is not None
            row.reuse_verify_failed_at = datetime.now(UTC)
        db.commit()
    now = [0.0]
    original = library_projects._standalone_original

    def slow(store: Any, activity: VaultActivity) -> Any:
        now[0] += 6.0
        return original(store, activity)

    monkeypatch.setattr(library_projects, "_standalone_original", slow)
    monkeypatch.setattr(library_projects, "monotonic", lambda: now[0])

    statuses = _verify(harness, user.email, ids)

    assert statuses[str(ids[3])] == "ready"
    assert [statuses[str(i)] for i in ids[:3]] == ["waiting"] * 3
