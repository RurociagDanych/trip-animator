from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from botocore.exceptions import EndpointConnectionError
from sqlalchemy import event
from test_library_projects import _seed_standalone_original
from trip_api import reuse_backfill
from trip_api.db import VaultActivity
from trip_api.reuse_backfill import backfill_reuse_verifications
from trip_api.reuse_preview import (
    has_valid_verification,
    mark_reuse_verified,
    reuse_fingerprint,
)

if TYPE_CHECKING:
    from conftest import AppHarness

NOW = datetime(2026, 12, 8, 12, tzinfo=UTC)


def _row(harness: AppHarness, activity_id: uuid.UUID) -> VaultActivity:
    with harness.session_factory() as db:
        activity = db.get(VaultActivity, activity_id)
        assert activity is not None
        return activity


def _run(harness: AppHarness, *, batch_size: int = 100, budget_s: float = 20.0, now: Any = NOW):
    return backfill_reuse_verifications(
        harness.session_factory,
        harness.store,
        batch_size=batch_size,
        budget_s=budget_s,
        now=now,
    )


def _break_silver(harness: AppHarness, activity_id: uuid.UUID) -> None:
    key = _row(harness, activity_id).silver_object_key
    assert key is not None
    harness.store.put_bytes(key, b"not a parquet file")


def test_backfill_verifies_at_most_batch_size_rows_per_run(harness: AppHarness) -> None:
    user = harness.create_user("backfill-batch@example.test")
    ids = [_seed_standalone_original(harness, user.id)[0] for _ in range(5)]

    assert _run(harness, batch_size=3) == {"verified": 3, "failed": 0}
    assert sum(has_valid_verification(_row(harness, i)) for i in ids) == 3
    assert _run(harness, batch_size=3) == {"verified": 2, "failed": 0}
    assert all(has_valid_verification(_row(harness, i)) for i in ids)
    assert _run(harness, batch_size=3) == {"verified": 0, "failed": 0}


def test_backfill_stops_when_the_time_budget_is_spent(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("backfill-budget@example.test")
    for _ in range(5):
        _seed_standalone_original(harness, user.id)
    clock = [0.0]
    original = reuse_backfill.standalone_original

    def slow(store: Any, activity: VaultActivity) -> Any:
        clock[0] += 2.0
        return original(store, activity)

    monkeypatch.setattr(reuse_backfill, "standalone_original", slow)
    monkeypatch.setattr(reuse_backfill, "monotonic", lambda: clock[0])

    assert _run(harness, budget_s=5.0) == {"verified": 3, "failed": 0}


def test_failed_rows_are_skipped_for_an_hour_and_do_not_starve_the_rest(
    harness: AppHarness,
) -> None:
    user = harness.create_user("backfill-fail@example.test")
    ids = sorted(_seed_standalone_original(harness, user.id)[0] for _ in range(4))
    for failing in ids[:2]:
        _break_silver(harness, failing)

    assert _run(harness, batch_size=2) == {"verified": 0, "failed": 2}
    assert all(_row(harness, i).reuse_verify_failed_at is not None for i in ids[:2])
    assert _run(harness, batch_size=2) == {"verified": 2, "failed": 0}
    assert _run(harness, batch_size=2, now=NOW + timedelta(minutes=59)) == {
        "verified": 0,
        "failed": 0,
    }
    assert _run(harness, batch_size=2, now=NOW + timedelta(minutes=61)) == {
        "verified": 0,
        "failed": 2,
    }


def test_backfill_ignores_rows_that_cannot_or_need_not_be_verified(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("backfill-skip@example.test")
    no_gps, disconnected, missing, done = (
        _seed_standalone_original(harness, user.id)[0] for _ in range(4)
    )
    with harness.session_factory() as db:
        db.get(VaultActivity, no_gps).has_gps = False  # type: ignore[union-attr]
        db.get(VaultActivity, disconnected).disconnected_at = NOW  # type: ignore[union-attr]
        db.get(VaultActivity, missing).silver_object_key = None  # type: ignore[union-attr]
        db.commit()
    assert _run(harness) == {"verified": 1, "failed": 0}
    assert has_valid_verification(_row(harness, done))

    def forbid(key: str) -> bytes:
        raise AssertionError(f"Unexpected object read {key}")

    monkeypatch.setattr(harness.store, "get_bytes", forbid)
    assert _run(harness) == {"verified": 0, "failed": 0}
    for untouched in (no_gps, disconnected, missing):
        assert _row(harness, untouched).reuse_verified_fingerprint is None


def test_no_database_transaction_is_open_during_object_reads(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("backfill-txn@example.test")
    for _ in range(2):
        _seed_standalone_original(harness, user.id)
    sessions: list[Any] = []

    def tracking_factory() -> Any:
        session = harness.session_factory()
        sessions.append(session)
        return session

    real_get = harness.store.get_bytes
    reads: list[str] = []

    def checked_get(key: str) -> bytes:
        reads.append(key)
        assert not any(s.in_transaction() for s in sessions), "transaction open during I/O"
        return real_get(key)

    monkeypatch.setattr(harness.store, "get_bytes", checked_get)
    result = backfill_reuse_verifications(
        tracking_factory, harness.store, batch_size=10, budget_s=20.0, now=NOW
    )

    assert result == {"verified": 2, "failed": 0}
    assert reads


def test_store_outage_ends_the_batch_without_recording_failures(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("backfill-outage@example.test")
    ids = [_seed_standalone_original(harness, user.id)[0] for _ in range(3)]

    def outage(store: Any, activity: VaultActivity) -> Any:
        raise ConnectionError("object store down")

    monkeypatch.setattr(reuse_backfill, "standalone_original", outage)

    assert _run(harness) == {"verified": 0, "failed": 0}
    assert all(_row(harness, i).reuse_verify_failed_at is None for i in ids)


def test_a_source_changed_during_the_read_is_not_marked(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("backfill-race@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id)
    original = reuse_backfill.standalone_original

    def verify_then_change(store: Any, activity: VaultActivity) -> Any:
        result = original(store, activity)
        with harness.session_factory() as db:
            row = db.get(VaultActivity, activity_id)
            assert row is not None
            row.source_sha256 = "f" * 64
            db.commit()
        return result

    monkeypatch.setattr(reuse_backfill, "standalone_original", verify_then_change)

    _run(harness)

    assert _row(harness, activity_id).reuse_verified_fingerprint is None


def test_a_stale_result_does_not_overwrite_a_fresher_mark(harness: AppHarness) -> None:
    user = harness.create_user("backfill-clobber@example.test")
    activity_id, _, _ = _seed_standalone_original(harness, user.id)
    fired: list[bool] = []

    def rewrite_before_update(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if fired or not statement.lstrip().upper().startswith("UPDATE VAULT_ACTIVITIES"):
            return
        fired.append(True)
        with harness.session_factory() as db:
            row = db.get(VaultActivity, activity_id)
            assert row is not None
            row.source_sha256 = "e" * 64
            mark_reuse_verified(row, NOW)
            db.commit()

    event.listen(harness.engine, "before_cursor_execute", rewrite_before_update)
    try:
        _run(harness)
    finally:
        event.remove(harness.engine, "before_cursor_execute", rewrite_before_update)

    row = _row(harness, activity_id)
    assert fired
    assert row.reuse_verified_fingerprint == reuse_fingerprint(row)


def test_a_row_that_raises_a_parse_error_is_failed_and_does_not_block_the_rest(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("backfill-poison@example.test")
    ids = sorted(_seed_standalone_original(harness, user.id)[0] for _ in range(3))
    original = reuse_backfill.standalone_original

    def poisoned(store: Any, activity: VaultActivity) -> Any:
        if activity.id == ids[0]:
            raise KeyError("odd bronze")
        return original(store, activity)

    monkeypatch.setattr(reuse_backfill, "standalone_original", poisoned)

    assert _run(harness) == {"verified": 2, "failed": 1}
    assert _row(harness, ids[0]).reuse_verify_failed_at is not None
    assert all(has_valid_verification(_row(harness, i)) for i in ids[1:])


def test_botocore_errors_end_the_batch_without_recording_failures(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = harness.create_user("backfill-botocore@example.test")
    ids = [_seed_standalone_original(harness, user.id)[0] for _ in range(2)]

    def outage(store: Any, activity: VaultActivity) -> Any:
        raise EndpointConnectionError(endpoint_url="http://store")

    monkeypatch.setattr(reuse_backfill, "standalone_original", outage)

    assert _run(harness) == {"verified": 0, "failed": 0}
    assert all(_row(harness, i).reuse_verify_failed_at is None for i in ids)


def test_a_stale_fingerprint_is_reverified_after_the_null_ones(harness: AppHarness) -> None:
    user = harness.create_user("backfill-stale@example.test")
    ids = sorted(_seed_standalone_original(harness, user.id)[0] for _ in range(3))
    with harness.session_factory() as db:
        stale = db.get(VaultActivity, ids[0])
        assert stale is not None
        stale.reuse_verified_fingerprint = "0" * 64
        stale.reuse_verified_at = NOW
        db.commit()

    assert _run(harness, batch_size=2) == {"verified": 2, "failed": 0}
    assert _row(harness, ids[0]).reuse_verified_fingerprint == "0" * 64
    assert _run(harness, batch_size=2) == {"verified": 1, "failed": 0}
    assert all(has_valid_verification(_row(harness, i)) for i in ids)
