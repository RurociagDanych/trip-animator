from __future__ import annotations

import hashlib
import json
import socket
import uuid
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import select
from trip_airflow.vault_sync_scheduler import discover_queue_and_process_vault_syncs
from trip_api.db import (
    IngestJob,
    OAuthConnection,
    Project,
    Stage,
    VaultActivity,
    VaultManualSyncCharge,
    VaultSyncState,
)
from trip_api.reuse_preview import has_valid_verification
from trip_api.security import encrypt_secret
from trip_api.vault_sync import bump_user_vault_version, start_or_resume_strava_vault_sync
from trip_telemetry import build_silver_dataframe, parse_strava_streams

if TYPE_CHECKING:
    from conftest import AirflowTaskHarness


def fake_public_getaddrinfo(
    *args: Any, **kwargs: Any
) -> list[tuple[socket.AddressFamily, socket.SocketKind, int, str, tuple[str, int]]]:
    _ = args, kwargs
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("151.101.1.69", 443))]


def test_scheduler_runs_real_vault_processor_and_keeps_payload_safe(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    user = airflow_harness.create_user("vault-worker@example.com")
    key = airflow_harness.settings.decoded_encryption_key
    with airflow_harness.session_factory() as db:
        db.add(
            OAuthConnection(
                user_id=user.id,
                provider="strava",
                external_athlete_id="9001",
                access_token_enc=encrypt_secret(
                    "access-token-secret", key, aad=f"oauth:{user.id}:strava".encode()
                ),
                refresh_token_enc=encrypt_secret(
                    "refresh-token-secret", key, aad=f"oauth:{user.id}:strava".encode()
                ),
                expires_at=datetime(2030, 1, 1, tzinfo=UTC),
                scope="read,activity:read_all",
            )
        )
        db.commit()

    requests: list[str] = []

    def strava_handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.headers.get("Authorization") != "Bearer access-token-secret":
            return httpx.Response(401)
        if request.url.path == "/api/v3/athlete":
            return httpx.Response(200, json={"id": 9001, "bikes": [], "shoes": []})
        if request.url.path == "/api/v3/athletes/9001/stats":
            return httpx.Response(200, json={"all_ride_totals": {"count": 1}})
        if request.url.path == "/api/v3/athlete/activities":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 7001,
                        "name": "Indoor ride without GPS",
                        "type": "VirtualRide",
                        "sport_type": "VirtualRide",
                        "start_date": "2025-04-01T12:00:00Z",
                        "start_latlng": [],
                        "end_latlng": [],
                        "distance": 12000,
                        "moving_time": 1800,
                    }
                ],
            )
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(socket, "getaddrinfo", fake_public_getaddrinfo)
    transport = httpx.MockTransport(strava_handler)
    now = datetime(2026, 6, 1, 12, tzinfo=UTC)
    result = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=now,
        max_pages_per_sync=2,
        http_client_factory=lambda: httpx.Client(transport=transport, follow_redirects=False),
    )

    assert result == {
        "connections_discovered": 1,
        "backfills_queued": 1,
        "incrementals_queued": 0,
        "syncs_claimed": 1,
        "syncs_completed": 1,
        "syncs_rate_limited": 0,
        "syncs_requeued": 0,
        "syncs_failed": 0,
        "enrichment_jobs_queued": 0,
        "ingest_jobs_claimed": 0,
        "ingest_jobs_succeeded": 0,
        "ingest_jobs_ignored": 0,
        "ingest_jobs_failed": 0,
        "ingest_jobs_deferred": 0,
        "reuse_backfill_verified": 0,
        "reuse_backfill_failed": 0,
    }
    assert requests == [
        "/api/v3/athlete",
        "/api/v3/athletes/9001/stats",
        "/api/v3/athlete/activities",
    ]
    assert "access-token-secret" not in json.dumps(result)
    assert "refresh-token-secret" not in json.dumps(result)

    with airflow_harness.session_factory() as db:
        state = db.scalar(select(VaultSyncState).where(VaultSyncState.user_id == user.id))
        activity = db.scalar(select(VaultActivity).where(VaultActivity.user_id == user.id))
        project = db.scalar(select(Project).where(Project.owner_user_id == user.id))
        assert state is not None
        assert state.mode == "full_backfill"
        assert state.status == "completed"
        assert state.backfill_completed_at is not None
        assert state.total_scanned == 1
        assert state.total_upserted == 1
        assert state.total_skipped_no_gps == 1
        assert activity is not None
        assert activity.external_activity_id == "7001"
        assert activity.name == "Indoor ride without GPS"
        assert activity.start_lat is None
        assert project is None


def test_scheduler_enriches_history_activity_into_standalone_artifacts(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    user = airflow_harness.create_user("history-enrichment@example.com")
    key = airflow_harness.settings.decoded_encryption_key
    with airflow_harness.session_factory() as db:
        db.add(
            OAuthConnection(
                user_id=user.id,
                provider="strava",
                external_athlete_id="9002",
                access_token_enc=encrypt_secret(
                    "history-access-token", key, aad=f"oauth:{user.id}:strava".encode()
                ),
                refresh_token_enc=encrypt_secret(
                    "history-refresh-token", key, aad=f"oauth:{user.id}:strava".encode()
                ),
                expires_at=datetime(2030, 1, 1, tzinfo=UTC),
                scope="read,activity:read_all",
            )
        )
        db.commit()

    summary = {
        "id": 7002,
        "name": "History ride with GPS",
        "type": "Ride",
        "sport_type": "Ride",
        "start_date": "2025-04-02T12:00:00Z",
        "start_latlng": [46.5, 11.8],
        "end_latlng": [46.52, 11.82],
        "map": {"summary_polyline": "_p~iF~ps|U_ulLnnqC_mqNvxq`@"},
        "distance": 3200,
        "moving_time": 600,
    }
    requests: list[str] = []

    def strava_handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.headers.get("Authorization") != "Bearer history-access-token":
            return httpx.Response(401)
        if request.url.path == "/api/v3/athlete":
            return httpx.Response(200, json={"id": 9002, "bikes": [], "shoes": []})
        if request.url.path == "/api/v3/athletes/9002/stats":
            return httpx.Response(200, json={"all_ride_totals": {"count": 1}})
        if request.url.path == "/api/v3/athlete/activities":
            return httpx.Response(200, json=[summary])
        if request.url.path == "/api/v3/activities/7002":
            return httpx.Response(200, json=summary)
        if request.url.path == "/api/v3/activities/7002/streams":
            return httpx.Response(
                200,
                json={
                    "latlng": {"data": [[46.5, 11.8], [46.51, 11.81], [46.52, 11.82]]},
                    "time": {"data": [0, 60, 120]},
                    "altitude": {"data": [1000, 1010, 1020]},
                },
            )
        return httpx.Response(404, json={"message": "Not Found"})

    monkeypatch.setattr(socket, "getaddrinfo", fake_public_getaddrinfo)
    transport = httpx.MockTransport(strava_handler)

    def client_factory() -> httpx.Client:
        return httpx.Client(transport=transport, follow_redirects=False)

    now = datetime(2026, 6, 2, 12, tzinfo=UTC)
    result = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=now,
        http_client_factory=client_factory,
    )

    assert result["syncs_completed"] == 1
    assert result["enrichment_jobs_queued"] == 1
    assert result["ingest_jobs_claimed"] == 1
    assert result["ingest_jobs_succeeded"] == 1
    assert result["ingest_jobs_failed"] == 0
    assert requests == [
        "/api/v3/athlete",
        "/api/v3/athletes/9002/stats",
        "/api/v3/athlete/activities",
        "/api/v3/activities/7002",
        "/api/v3/activities/7002/streams",
    ]

    with airflow_harness.session_factory() as db:
        activity = db.scalar(select(VaultActivity).where(VaultActivity.strava_activity_id == 7002))
        job = db.scalar(select(IngestJob).where(IngestJob.external_object_id == 7002))
        assert activity is not None
        assert activity.has_gps is True
        assert activity.bronze_object_key is not None
        assert activity.silver_object_key is not None
        assert activity.source_stage_id is None
        assert job is not None and job.status == "succeeded"
        assert db.scalars(select(Project)).all() == []
        assert db.scalars(select(Stage)).all() == []
        bronze = airflow_harness.store.get_bytes(activity.bronze_object_key)
        silver = airflow_harness.store.get_bytes(activity.silver_object_key)
        assert json.loads(bronze) == {
            "activity": summary,
            "streams": {
                "latlng": {"data": [[46.5, 11.8], [46.51, 11.81], [46.52, 11.82]]},
                "time": {"data": [0, 60, 120]},
                "altitude": {"data": [1000, 1010, 1020]},
            },
        }
        assert silver

    request_count = len(requests)
    repeated = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=now + timedelta(minutes=1),
        http_client_factory=client_factory,
    )
    assert repeated["enrichment_jobs_queued"] == 0
    assert repeated["ingest_jobs_claimed"] == 0
    assert len(requests) == request_count


def test_scheduler_does_not_reset_active_or_rate_limited_progress(
    airflow_harness: AirflowTaskHarness,
) -> None:
    running_user = airflow_harness.create_user("running@example.com")
    limited_user = airflow_harness.create_user("limited@example.com")
    now = datetime(2026, 6, 1, 12, tzinfo=UTC)
    with airflow_harness.session_factory() as db:
        for user, status, retry_at in (
            (running_user, "running", None),
            (limited_user, "rate_limited", now + timedelta(hours=1)),
        ):
            db.add(
                OAuthConnection(
                    user_id=user.id,
                    provider="strava",
                    external_athlete_id=str(user.id),
                    access_token_enc="encrypted-access",
                    refresh_token_enc="encrypted-refresh",
                    expires_at=now + timedelta(hours=2),
                    scope="read",
                )
            )
            db.add(
                VaultSyncState(
                    user_id=user.id,
                    provider="strava",
                    status=status,
                    phase="importing_activities" if status == "running" else "rate_limit_paused",
                    mode="full_backfill",
                    started_at=now - timedelta(hours=1),
                    backfill_cursor_before_epoch=1_700_000_000,
                    current_page=7,
                    total_scanned=321,
                    total_upserted=300,
                    total_skipped_no_gps=11,
                    next_retry_at=retry_at,
                    lease_expires_at=(now + timedelta(hours=1)) if status == "running" else None,
                )
            )
        db.commit()

    result = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=now,
    )

    assert result["backfills_queued"] == 0
    assert result["incrementals_queued"] == 0
    assert result["syncs_claimed"] == 0
    with airflow_harness.session_factory() as db:
        states = list(db.scalars(select(VaultSyncState).order_by(VaultSyncState.user_id)).all())
        assert len(states) == 2
        for state in states:
            assert state.status in {"running", "rate_limited"}
            assert state.mode == "full_backfill"
            assert state.current_page == 7
            assert state.total_scanned == 321
            assert state.total_upserted == 300
            assert state.total_skipped_no_gps == 11
            assert state.backfill_cursor_before_epoch == 1_700_000_000


def _seed_strava_connection(
    airflow_harness: AirflowTaskHarness,
    user_id: Any,
    *,
    athlete_id: str,
) -> None:
    key = airflow_harness.settings.decoded_encryption_key
    with airflow_harness.session_factory() as db:
        db.add(
            OAuthConnection(
                user_id=user_id,
                provider="strava",
                external_athlete_id=athlete_id,
                access_token_enc=encrypt_secret(
                    "access-token-secret", key, aad=f"oauth:{user_id}:strava".encode()
                ),
                refresh_token_enc=encrypt_secret(
                    "refresh-token-secret", key, aad=f"oauth:{user_id}:strava".encode()
                ),
                expires_at=datetime(2030, 1, 1, tzinfo=UTC),
                scope="read,activity:read_all",
            )
        )
        db.commit()


def test_scheduler_enforces_rolling_daily_cadence_and_single_call_incremental(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    user = airflow_harness.create_user("daily-cadence@example.com")
    _seed_strava_connection(airflow_harness, user.id, athlete_id="9101")
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    with airflow_harness.session_factory() as db:
        db.add(
            VaultSyncState(
                user_id=user.id,
                provider="strava",
                status="completed",
                phase="completed",
                mode="incremental",
                backfill_completed_at=t0 - timedelta(days=3),
                last_completed_at=t0,
                last_synced_at=t0 - timedelta(hours=30),
                updated_at=t0 - timedelta(hours=30),
            )
        )
        db.commit()

    requests: list[str] = []

    def strava_handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == "/api/v3/athlete/activities":
            return httpx.Response(200, json=[])
        return httpx.Response(500, json={"message": f"unexpected {request.url.path}"})

    monkeypatch.setattr(socket, "getaddrinfo", fake_public_getaddrinfo)
    transport = httpx.MockTransport(strava_handler)

    def client_factory() -> httpx.Client:
        return httpx.Client(transport=transport, follow_redirects=False)

    early = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=t0 + timedelta(hours=23, minutes=59),
        http_client_factory=client_factory,
    )
    assert early["incrementals_queued"] == 0
    assert early["syncs_claimed"] == 0
    assert requests == []

    due = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=t0 + timedelta(hours=24),
        http_client_factory=client_factory,
    )
    assert due["incrementals_queued"] == 1
    assert due["syncs_claimed"] == 1
    assert due["syncs_completed"] == 1
    assert requests == ["/api/v3/athlete/activities"]

    manual_time = t0 + timedelta(hours=30)
    with airflow_harness.session_factory() as db:
        start_or_resume_strava_vault_sync(
            db,
            airflow_harness.settings,
            user_id=user.id,
            mode="incremental",
            now=manual_time,
            charge_manual_budget=True,
        )
    manual_run = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=manual_time,
        http_client_factory=client_factory,
    )
    assert manual_run["incrementals_queued"] == 0
    assert manual_run["syncs_completed"] == 1

    after_manual_early = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=t0 + timedelta(hours=48),
        http_client_factory=client_factory,
    )
    assert after_manual_early["incrementals_queued"] == 0
    assert after_manual_early["syncs_claimed"] == 0

    after_manual_due = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=manual_time + timedelta(hours=24),
        http_client_factory=client_factory,
    )
    assert after_manual_due["incrementals_queued"] == 1
    assert after_manual_due["syncs_completed"] == 1


def test_scheduler_respects_configurable_daily_sync_interval(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    user = airflow_harness.create_user("custom-interval@example.com")
    _seed_strava_connection(airflow_harness, user.id, athlete_id="9102")
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    with airflow_harness.session_factory() as db:
        db.add(
            VaultSyncState(
                user_id=user.id,
                provider="strava",
                status="completed",
                phase="completed",
                mode="incremental",
                backfill_completed_at=t0 - timedelta(days=1),
                last_completed_at=t0,
                last_synced_at=t0,
            )
        )
        db.commit()

    custom_settings = airflow_harness.settings.model_copy(
        update={"strava_daily_sync_interval_s": 7200}
    )
    monkeypatch.setattr(socket, "getaddrinfo", fake_public_getaddrinfo)
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json=[]))

    def client_factory() -> httpx.Client:
        return httpx.Client(transport=transport, follow_redirects=False)

    early = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        custom_settings,
        now=t0 + timedelta(hours=1, minutes=59),
        http_client_factory=client_factory,
    )
    assert early["incrementals_queued"] == 0

    due = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        custom_settings,
        now=t0 + timedelta(hours=2),
        http_client_factory=client_factory,
    )
    assert due["incrementals_queued"] == 1
    assert due["syncs_completed"] == 1


def test_scheduler_retries_failed_incremental_from_last_failed_at_or_started_at(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    user_with_failed_ts = airflow_harness.create_user("failed-inc@example.com")
    user_fallback_started = airflow_harness.create_user("failed-inc-legacy@example.com")
    _seed_strava_connection(airflow_harness, user_with_failed_ts.id, athlete_id="9103")
    _seed_strava_connection(airflow_harness, user_fallback_started.id, athlete_id="9104")

    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    with airflow_harness.session_factory() as db:
        db.add(
            VaultSyncState(
                user_id=user_with_failed_ts.id,
                provider="strava",
                status="failed",
                phase="failed",
                mode="incremental",
                backfill_completed_at=t0 - timedelta(days=2),
                started_at=t0 - timedelta(minutes=10),
                last_failed_at=t0,
            )
        )
        db.add(
            VaultSyncState(
                user_id=user_fallback_started.id,
                provider="strava",
                status="failed",
                phase="failed",
                mode="incremental",
                backfill_completed_at=t0 - timedelta(days=2),
                started_at=t0,
                last_failed_at=None,
            )
        )
        db.commit()

    monkeypatch.setattr(socket, "getaddrinfo", fake_public_getaddrinfo)
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, json=[]))

    def client_factory() -> httpx.Client:
        return httpx.Client(transport=transport, follow_redirects=False)

    early = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=t0 + timedelta(hours=23, minutes=59),
        http_client_factory=client_factory,
    )
    assert early["incrementals_queued"] == 0
    assert early["syncs_claimed"] == 0

    with airflow_harness.session_factory() as db:
        bump_user_vault_version(db, user_with_failed_ts.id)
        db.commit()

    due = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=t0 + timedelta(hours=24),
        http_client_factory=client_factory,
    )
    assert due["incrementals_queued"] == 2
    assert due["syncs_completed"] == 2


def test_scheduler_skips_failed_incomplete_backfill_even_after_daily_interval(
    airflow_harness: AirflowTaskHarness,
) -> None:
    user = airflow_harness.create_user("failed-backfill@example.com")
    _seed_strava_connection(airflow_harness, user.id, athlete_id="9105")
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    with airflow_harness.session_factory() as db:
        db.add(
            VaultSyncState(
                user_id=user.id,
                provider="strava",
                status="failed",
                phase="failed",
                mode="full_backfill",
                backfill_completed_at=None,
                started_at=t0,
                last_failed_at=t0,
            )
        )
        db.commit()

    result = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=t0 + timedelta(hours=48),
    )
    assert result["backfills_queued"] == 0
    assert result["incrementals_queued"] == 0
    assert result["syncs_claimed"] == 0


def test_scheduler_promotes_idle_gpx_first_state_to_full_backfill(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    user = airflow_harness.create_user("gpx-first@example.com")
    with airflow_harness.session_factory() as db:
        bump_user_vault_version(db, user.id)
        db.commit()
    _seed_strava_connection(airflow_harness, user.id, athlete_id="9106")

    def strava_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/athlete":
            return httpx.Response(200, json={"id": 9106, "bikes": [], "shoes": []})
        if request.url.path == "/api/v3/athletes/9106/stats":
            return httpx.Response(200, json={"all_ride_totals": {"count": 0}})
        if request.url.path == "/api/v3/athlete/activities":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(socket, "getaddrinfo", fake_public_getaddrinfo)
    transport = httpx.MockTransport(strava_handler)
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    result = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=now,
        http_client_factory=lambda: httpx.Client(transport=transport, follow_redirects=False),
    )

    assert result["backfills_queued"] == 1
    assert result["incrementals_queued"] == 0
    assert result["syncs_completed"] == 1
    with airflow_harness.session_factory() as db:
        state = db.scalar(select(VaultSyncState).where(VaultSyncState.user_id == user.id))
        assert state is not None
        assert state.mode == "full_backfill"
        assert state.status == "completed"
        assert state.backfill_completed_at is not None


def test_scheduler_uses_last_synced_at_then_updated_at_when_last_completed_at_is_null(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    users = {}
    for name, synced_at, updated_at in (
        ("null-completed-synced", t0 - timedelta(hours=30), t0 - timedelta(hours=1)),
        ("null-completed-updated", None, t0 - timedelta(hours=30)),
        ("null-completed-recent", t0 - timedelta(hours=2), t0 - timedelta(hours=40)),
    ):
        user = airflow_harness.create_user(f"{name}@example.com")
        _seed_strava_connection(airflow_harness, user.id, athlete_id=f"92{len(users)}0")
        users[name] = user.id
        with airflow_harness.session_factory() as db:
            db.add(
                VaultSyncState(
                    user_id=user.id,
                    provider="strava",
                    status="completed",
                    phase="completed",
                    mode="incremental",
                    backfill_completed_at=t0 - timedelta(days=3),
                    last_completed_at=None,
                    last_synced_at=synced_at,
                    updated_at=updated_at,
                )
            )
            db.commit()

    monkeypatch.setattr(socket, "getaddrinfo", fake_public_getaddrinfo)
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=[]))
    result = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=t0,
        http_client_factory=lambda: httpx.Client(transport=transport, follow_redirects=False),
    )

    assert result["incrementals_queued"] == 2
    with airflow_harness.session_factory() as db:
        started = {
            name: db.scalar(
                select(VaultSyncState.started_at).where(VaultSyncState.user_id == user_id)
            )
            for name, user_id in users.items()
        }
    assert started["null-completed-synced"] is not None
    assert started["null-completed-updated"] is not None
    assert started["null-completed-recent"] is None


def test_scheduler_promotes_completed_state_without_backfill_to_full_backfill_once(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    user = airflow_harness.create_user("legacy-completed@example.com")
    _seed_strava_connection(airflow_harness, user.id, athlete_id="9107")
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    with airflow_harness.session_factory() as db:
        db.add(
            VaultSyncState(
                user_id=user.id,
                provider="strava",
                status="completed",
                phase="completed",
                mode="incremental",
                backfill_completed_at=None,
                last_completed_at=now - timedelta(hours=1),
            )
        )
        db.commit()

    def strava_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/athlete":
            return httpx.Response(200, json={"id": 9107, "bikes": [], "shoes": []})
        if request.url.path == "/api/v3/athletes/9107/stats":
            return httpx.Response(200, json={"all_ride_totals": {"count": 0}})
        if request.url.path == "/api/v3/athlete/activities":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    monkeypatch.setattr(socket, "getaddrinfo", fake_public_getaddrinfo)
    transport = httpx.MockTransport(strava_handler)

    def client_factory() -> httpx.Client:
        return httpx.Client(transport=transport, follow_redirects=False)

    first = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=now,
        http_client_factory=client_factory,
    )
    assert first["backfills_queued"] == 1
    assert first["syncs_completed"] == 1
    with airflow_harness.session_factory() as db:
        state = db.scalar(select(VaultSyncState).where(VaultSyncState.user_id == user.id))
        assert state is not None
        assert state.mode == "full_backfill"
        assert state.backfill_completed_at is not None

    second = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=now + timedelta(hours=1),
        http_client_factory=client_factory,
    )
    assert second["backfills_queued"] == 0
    assert second["incrementals_queued"] == 0


def test_scheduler_does_not_count_a_sync_that_became_active_before_the_lock(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    import trip_api.vault_sync as vault_sync_mod

    user = airflow_harness.create_user("raced-enqueue@example.com")
    _seed_strava_connection(airflow_harness, user.id, athlete_id="9108")
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    with airflow_harness.session_factory() as db:
        db.add(
            VaultSyncState(
                user_id=user.id,
                provider="strava",
                status="completed",
                phase="completed",
                mode="incremental",
                backfill_completed_at=now - timedelta(days=3),
                last_completed_at=now - timedelta(days=2),
            )
        )
        db.commit()

    real_lock = vault_sync_mod._lock_user_vault_sync_state

    def racing_lock(*args: Any, **kwargs: Any) -> Any:
        with airflow_harness.session_factory() as other:
            row = other.scalar(select(VaultSyncState).where(VaultSyncState.user_id == user.id))
            assert row is not None
            row.status = "queued"
            row.current_page = 3
            other.commit()
        return real_lock(*args, **kwargs)

    monkeypatch.setattr(vault_sync_mod, "_lock_user_vault_sync_state", racing_lock)
    result = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory, airflow_harness.settings, now=now
    )

    assert result["incrementals_queued"] == 0
    assert result["backfills_queued"] == 0


def test_scheduler_drains_webhooks_and_enrichment_regardless_of_sync_budget(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    user = airflow_harness.create_user("budget-exempt@example.com")
    _seed_strava_connection(airflow_harness, user.id, athlete_id="9107")
    t0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    with airflow_harness.session_factory() as db:
        db.add(
            VaultSyncState(
                user_id=user.id,
                provider="strava",
                status="completed",
                phase="completed",
                mode="incremental",
                backfill_completed_at=t0 - timedelta(days=1),
                last_completed_at=t0,
                last_synced_at=t0,
            )
        )
        for idx in range(airflow_harness.settings.strava_manual_sync_limit):
            db.add(
                VaultManualSyncCharge(
                    user_id=user.id,
                    created_at=t0 - timedelta(minutes=idx + 1),
                )
            )
        db.add(
            IngestJob(
                provider="strava",
                event_type="create",
                external_owner_id="9107",
                external_object_id=8801,
                payload_json={"aspect_type": "create", "object_type": "activity"},
                status="queued",
            )
        )
        db.add(
            VaultActivity(
                user_id=user.id,
                source_provider="strava",
                external_activity_id="8802",
                strava_activity_id=8802,
                name="Pending enrichment ride",
                raw_sport_type="Ride",
                activity_type="cycling",
                started_at=t0 - timedelta(hours=2),
                local_date=date(2026, 6, 1),
                has_gps=True,
                silver_object_key=None,
            )
        )
        db.commit()

    def make_activity(activity_id: int, name: str) -> dict[str, Any]:
        return {
            "id": activity_id,
            "name": name,
            "type": "Ride",
            "sport_type": "Ride",
            "start_date": "2026-06-01T10:00:00Z",
            "start_latlng": [46.5, 11.8],
            "end_latlng": [46.52, 11.82],
            "map": {"summary_polyline": "_p~iF~ps|U_ulLnnqC_mqNvxq`@"},
            "distance": 3200,
            "moving_time": 600,
        }

    streams_payload = {
        "latlng": {"data": [[46.5, 11.8], [46.51, 11.81], [46.52, 11.82]]},
        "time": {"data": [0, 60, 120]},
        "altitude": {"data": [1000, 1010, 1020]},
    }

    def strava_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v3/activities/8801":
            return httpx.Response(200, json=make_activity(8801, "Webhook ride"))
        if request.url.path == "/api/v3/activities/8801/streams":
            return httpx.Response(200, json=streams_payload)
        if request.url.path == "/api/v3/activities/8802":
            return httpx.Response(200, json=make_activity(8802, "Pending enrichment ride"))
        if request.url.path == "/api/v3/activities/8802/streams":
            return httpx.Response(200, json=streams_payload)
        return httpx.Response(404)

    monkeypatch.setattr(socket, "getaddrinfo", fake_public_getaddrinfo)
    transport = httpx.MockTransport(strava_handler)
    result = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory,
        airflow_harness.settings,
        now=t0 + timedelta(minutes=1),
        http_client_factory=lambda: httpx.Client(transport=transport, follow_redirects=False),
    )

    assert result["backfills_queued"] == 0
    assert result["incrementals_queued"] == 0
    assert result["syncs_claimed"] == 0
    assert result["enrichment_jobs_queued"] == 1
    assert result["ingest_jobs_claimed"] == 2
    assert result["ingest_jobs_succeeded"] == 2
    assert result["ingest_jobs_failed"] == 0


def _seed_original(
    harness: AirflowTaskHarness, user_id: uuid.UUID, *, broken: bool = False
) -> uuid.UUID:
    activity_id = uuid.uuid4()
    strava_id = 93000 + activity_id.int % 1_000_000
    streams = {
        "latlng": {"data": [[1.0, 2.0], [1.001, 2.001], [1.002, 2.002]]},
        "time": {"data": [0, 60, 120]},
        "altitude": {"data": [100.0, 110.0, 120.0]},
    }
    started_at = datetime(2025, 1, 1, tzinfo=UTC)
    raw_bronze = json.dumps(
        {
            "activity": {
                "id": strava_id,
                "name": "Ride",
                "start_date": started_at.isoformat().replace("+00:00", "Z"),
            },
            "streams": streams,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    parsed = parse_strava_streams(streams, start_date=started_at, name="Ride")
    frame, _ = build_silver_dataframe(parsed, trip_id="source", stage_id="source")
    silver = BytesIO()
    frame.write_parquet(silver)
    bronze_key = f"bronze/{activity_id}/original.json"
    silver_key = f"silver/{activity_id}/original.parquet"
    harness.store.put_bytes(bronze_key, raw_bronze)
    harness.store.put_bytes(silver_key, b"not a parquet file" if broken else silver.getvalue())
    with harness.session_factory() as db:
        db.add(
            VaultActivity(
                id=activity_id,
                user_id=user_id,
                source_provider="strava",
                external_activity_id=str(strava_id),
                strava_activity_id=strava_id,
                name="Ride",
                activity_type="cycling",
                started_at=started_at,
                local_date=started_at.date(),
                bronze_object_key=bronze_key,
                silver_object_key=silver_key,
                source_sha256=hashlib.sha256(raw_bronze).hexdigest(),
                has_gps=True,
                tile_precision="full_stream",
            )
        )
        db.commit()
    return activity_id


def _verified(harness: AirflowTaskHarness, ids: list[uuid.UUID]) -> int:
    with harness.session_factory() as db:
        return sum(has_valid_verification(db.get(VaultActivity, i)) for i in ids)  # type: ignore[arg-type]


def test_scheduler_backfills_reuse_verification_in_bounded_batches(
    airflow_harness: AirflowTaskHarness,
) -> None:
    user = airflow_harness.create_user("backfill-dag@example.com")
    ids = [_seed_original(airflow_harness, user.id) for _ in range(3)]
    settings = airflow_harness.settings.model_copy(update={"reuse_backfill_batch_size": 2})
    now = datetime(2026, 6, 1, 12, tzinfo=UTC)

    first = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory, settings, now=now
    )
    second = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory, settings, now=now
    )
    third = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory, settings, now=now
    )

    assert [r["reuse_backfill_verified"] for r in (first, second, third)] == [2, 1, 0]
    assert [r["reuse_backfill_failed"] for r in (first, second, third)] == [0, 0, 0]
    assert _verified(airflow_harness, ids) == 3


def test_scheduler_reports_failed_backfill_rows_and_does_not_retry_them_at_once(
    airflow_harness: AirflowTaskHarness,
) -> None:
    user = airflow_harness.create_user("backfill-dag-fail@example.com")
    good = _seed_original(airflow_harness, user.id)
    _seed_original(airflow_harness, user.id, broken=True)
    now = datetime(2026, 6, 1, 12, tzinfo=UTC)

    first = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory, airflow_harness.settings, now=now
    )
    second = discover_queue_and_process_vault_syncs(
        airflow_harness.session_factory, airflow_harness.settings, now=now + timedelta(minutes=1)
    )

    assert (first["reuse_backfill_verified"], first["reuse_backfill_failed"]) == (1, 1)
    assert (second["reuse_backfill_verified"], second["reuse_backfill_failed"]) == (0, 0)
    assert _verified(airflow_harness, [good]) == 1
