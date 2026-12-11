from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
import httpx
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest
from airflow.exceptions import AirflowTaskTerminated, AirflowTaskTimeout
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from trip_airflow.dbt_gold import (
    GOLD_FULL_REFRESH_TIMEOUT_SECONDS,
    _dbt_gold_schema_version,
    _validate_gold_db,
    discover_silver_parquets,
    materialize_gold_marts,
    validate_gold_marts,
)
from trip_airflow.gold.layout import user_gold_db_path, user_gold_dir, user_silver_cache_dir
from trip_airflow.maintenance_audit import (
    ReconciliationError,
    SilverAuditError,
    reconcile_postgres_and_object_store,
    run_retention_reap,
    validate_silver_parquet_metadata,
)
from trip_airflow.storage_helpers import list_object_keys, object_exists
from trip_airflow.strava_sync import (
    StravaUpstreamError,
    discover_active_strava_connections,
    summarize_strava_sync,
    sync_strava_connection,
)
from trip_api.db import (
    AuditEvent,
    OAuthConnection,
    OAuthState,
    Project,
    RateLimitRecord,
    RenderJob,
    SessionRecord,
    Stage,
    VaultActivity,
)
from trip_api.security import SsrfBlockedError, decrypt_secret, encrypt_secret
from trip_api.services import stage_lod_cache_key
from trip_telemetry import (
    DbtBuildError,
    DbtNodeFailure,
    SummitNamesLoader,
    build_silver_dataframe,
    parse_gpx_bytes,
    write_silver_parquet,
)

if TYPE_CHECKING:
    from conftest import AirflowTaskHarness

from conftest import SAMPLE_GPX, FakeObjectStore, fake_public_getaddrinfo

GOLD_USER = uuid.UUID("00000000-0000-4000-8000-000000000001")


@contextmanager
def _db_session_with_stage(
    *,
    project_id: uuid.UUID | None = None,
    stage_id: uuid.UUID | None = None,
    silver_key: str = "silver/proj/stage.parquet",
) -> Iterator[Session]:
    engine = create_engine("sqlite:///:memory:")
    Project.__table__.create(engine)
    Stage.__table__.create(engine)
    project_id = project_id or uuid.uuid4()
    try:
        with Session(engine) as db:
            db.add(Project(id=project_id, owner_user_id=GOLD_USER, title="Gold", settings_json={}))
            db.add(
                Stage(
                    id=stage_id or uuid.uuid4(),
                    project_id=project_id,
                    source_type="gpx",
                    name="Synthetic Stage",
                    stage_order=1,
                    day_index=1,
                    bronze_object_key="bronze/proj/stage.gpx",
                    silver_object_key=silver_key,
                    point_count=3,
                    distance_m=100.0,
                )
            )
            db.commit()
            yield db
    finally:
        engine.dispose()


def test_dbt_gold_pipeline_empty_store_and_materialization(
    airflow_harness: AirflowTaskHarness,
) -> None:
    with airflow_harness.session_factory() as db:
        empty_summary = discover_silver_parquets(db)
        assert empty_summary == {
            "silver_count": 0,
            "stage_ids_count": 0,
            "project_ids_count": 0,
        }
        with pytest.raises(ValueError, match="No Silver Parquet"):
            materialize_gold_marts(
                db, airflow_harness.store, GOLD_USER, gold_dir=airflow_harness.gold_dir
            )

    user = airflow_harness.create_user("gold@example.com")
    proj = airflow_harness.create_project(user.id, "Gold Tour")
    stage1 = airflow_harness.ingest_sample_stage(proj, name="Stage 1")

    gpx2 = SAMPLE_GPX.replace(b"2000-01-01T08:", b"2000-01-02T09:")
    stage2 = airflow_harness.ingest_sample_stage(proj, name="Stage 2", gpx_bytes=gpx2)

    # .lod.json.gz files exist in silver/, but discovery must count only active stage parquets.
    lod_key = stage_lod_cache_key(proj.id, stage1.id)
    assert object_exists(airflow_harness.store, lod_key)

    with airflow_harness.session_factory() as db:
        discovered = discover_silver_parquets(db)
        assert discovered == {
            "silver_count": 2,
            "stage_ids_count": 2,
            "project_ids_count": 1,
        }

        mat = materialize_gold_marts(
            db, airflow_harness.store, user.id, gold_dir=airflow_harness.gold_dir
        )
    assert mat["status"] == "success"
    assert mat["silver_count"] == 2

    duckdb_file = user_gold_db_path(airflow_harness.gold_dir, user.id)
    assert duckdb_file.is_file()

    validated = validate_gold_marts(
        user_id=user.id,
        gold_dir=airflow_harness.gold_dir,
        expected_stage_count=2,
    )
    assert validated["validated"] is True
    assert validated["stage_count"] == 2
    assert validated["daily_row_count"] == 2
    assert validated["total_points"] == stage1.point_count + stage2.point_count
    assert validated["total_distance_m"] > 0.0

    with pytest.raises(ValueError, match="row count"):
        validate_gold_marts(
            user_id=user.id, gold_dir=airflow_harness.gold_dir, expected_stage_count=99
        )


def test_dbt_gold_pipeline_s3_fake_store_parity(tmp_path: Path) -> None:
    fake_store = FakeObjectStore()
    parsed = parse_gpx_bytes(SAMPLE_GPX)
    proj_uuid = uuid.uuid4()
    stage_uuid = uuid.uuid4()
    proj_id = str(proj_uuid)
    stage_id = str(stage_uuid)
    df, _ = build_silver_dataframe(parsed, trip_id=proj_id, stage_id=stage_id)
    pq_path = write_silver_parquet(df, tmp_path / "stage.parquet")

    silver_key = f"silver/{proj_id}/{stage_id}.parquet"
    fake_store.put_bytes(silver_key, pq_path.read_bytes())
    fake_store.put_bytes(f"silver/{proj_id}/{stage_id}.lod.json.gz", b"gz-cache")

    assert list_object_keys(fake_store, prefix="silver/") == [
        f"silver/{proj_id}/{stage_id}.lod.json.gz",
        silver_key,
    ]
    assert object_exists(fake_store, silver_key)
    assert not object_exists(fake_store, f"silver/{proj_id}/missing.parquet")

    gold_dir = tmp_path / "gold_s3"
    with _db_session_with_stage(
        project_id=proj_uuid, stage_id=stage_uuid, silver_key=silver_key
    ) as db:
        discovered = discover_silver_parquets(db)
        assert discovered == {"silver_count": 1, "stage_ids_count": 1, "project_ids_count": 1}
        materialize_gold_marts(db, fake_store, GOLD_USER, gold_dir=gold_dir)
    validated = validate_gold_marts(user_id=GOLD_USER, gold_dir=gold_dir, expected_stage_count=1)
    assert validated["stage_count"] == 1

    con = duckdb.connect(str(user_gold_db_path(gold_dir, GOLD_USER)))
    try:
        con.execute("UPDATE mart_stage_summary SET total_distance_m = -1.0")
    finally:
        con.close()
    with pytest.raises(ValueError, match="invalid/negative"):
        validate_gold_marts(user_id=GOLD_USER, gold_dir=gold_dir, expected_stage_count=1)


def test_strava_incremental_sync_discovery_refresh_dedup_and_ssrf(
    airflow_harness: AirflowTaskHarness,
    monkeypatch: Any,
) -> None:
    active_user = airflow_harness.create_user("active@example.com", is_active=True)
    inactive_user = airflow_harness.create_user("inactive@example.com", is_active=False)
    key = airflow_harness.settings.decoded_encryption_key

    with airflow_harness.session_factory() as db:
        active_conn = OAuthConnection(
            user_id=active_user.id,
            provider="strava",
            external_athlete_id="9001",
            access_token_enc=encrypt_secret(
                "old-access-secret-tok", key, aad=f"oauth:{active_user.id}:strava".encode()
            ),
            refresh_token_enc=encrypt_secret(
                "old-refresh-secret-tok", key, aad=f"oauth:{active_user.id}:strava".encode()
            ),
            expires_at=datetime.now(UTC) - timedelta(minutes=5),
            scope="read,activity:read_all",
        )
        inactive_conn = OAuthConnection(
            user_id=inactive_user.id,
            provider="strava",
            external_athlete_id="9002",
            access_token_enc=encrypt_secret(
                "inactive-tok", key, aad=f"oauth:{inactive_user.id}:strava".encode()
            ),
            refresh_token_enc=encrypt_secret(
                "inactive-ref", key, aad=f"oauth:{inactive_user.id}:strava".encode()
            ),
            expires_at=datetime.now(UTC) + timedelta(hours=2),
            scope="read",
        )
        other_provider = OAuthConnection(
            user_id=active_user.id,
            provider="garmin",
            external_athlete_id="9003",
            access_token_enc="v1:unused",
            refresh_token_enc="v1:unused",
            expires_at=datetime.now(UTC) + timedelta(hours=2),
            scope="read",
        )
        db.add_all([active_conn, inactive_conn, other_provider])
        db.commit()
        active_conn_id = active_conn.id

    with airflow_harness.session_factory() as db:
        discovered = discover_active_strava_connections(db)
    assert discovered == [{"connection_id": str(active_conn_id), "user_id": str(active_user.id)}]
    assert set(discovered[0].keys()) == {"connection_id", "user_id"}

    manual_proj = airflow_harness.create_project(active_user.id, "Manual Tour")
    airflow_harness.ingest_sample_stage(
        manual_proj, name="Already Imported", strava_activity_id=101
    )

    # SSRF negative tests before monkeypatching DNS
    with airflow_harness.session_factory() as db:
        bad_http = airflow_harness.settings.model_copy(
            update={"strava_api_base_url": "http://www.strava.com"}
        )
        with pytest.raises(SsrfBlockedError):
            sync_strava_connection(
                db=db,
                store=airflow_harness.store,
                settings=bad_http,
                connection_id=active_conn_id,
                user_id=active_user.id,
            )
        bad_loopback = airflow_harness.settings.model_copy(
            update={"strava_api_base_url": "https://127.0.0.1"}
        )
        with pytest.raises(SsrfBlockedError):
            sync_strava_connection(
                db=db,
                store=airflow_harness.store,
                settings=bad_loopback,
                connection_id=active_conn_id,
                user_id=active_user.id,
            )
        bad_metadata = airflow_harness.settings.model_copy(
            update={"strava_api_base_url": "https://169.254.169.254"}
        )
        with pytest.raises(SsrfBlockedError):
            sync_strava_connection(
                db=db,
                store=airflow_harness.store,
                settings=bad_metadata,
                connection_id=active_conn_id,
                user_id=active_user.id,
            )

    monkeypatch.setattr(socket, "getaddrinfo", fake_public_getaddrinfo)

    # 302 redirect from Strava upstream must be rejected
    redirect_transport = httpx.MockTransport(
        lambda req: httpx.Response(302, headers={"Location": "https://evil.example/steal"})
    )
    with airflow_harness.session_factory() as db:
        with pytest.raises(StravaUpstreamError, match="redirect"):
            sync_strava_connection(
                db=db,
                store=airflow_harness.store,
                settings=airflow_harness.settings,
                connection_id=active_conn_id,
                user_id=active_user.id,
                http_client_factory=lambda: httpx.Client(
                    transport=redirect_transport, follow_redirects=False
                ),
            )

    seen_auth_headers: list[str] = []

    def strava_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/oauth/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "fresh-access-secret-tok",
                    "refresh_token": "fresh-refresh-secret-tok",
                    "expires_at": int((datetime.now(UTC) + timedelta(hours=6)).timestamp()),
                },
            )
        seen_auth_headers.append(request.headers.get("Authorization", ""))
        if path == "/api/v3/athlete/activities":
            return httpx.Response(
                200,
                json=[
                    {"id": 101, "name": "Duplicate", "start_latlng": [0.1, 0.2]},
                    {"id": 102, "name": "Indoor Trainer", "start_latlng": []},
                    {"id": 103, "name": "Sample Climb", "start_latlng": [0.12, 0.22]},
                    {"id": 104, "name": "Corrupt Empty Stream", "start_latlng": [0.13, 0.41]},
                ],
            )
        if path == "/api/v3/activities/103":
            return httpx.Response(
                200,
                json={
                    "id": 103,
                    "name": "Sample Climb",
                    "sport_type": "Ride",
                    "start_date": "2001-07-02T07:30:00Z",
                },
            )
        if path == "/api/v3/activities/103/streams":
            return httpx.Response(
                200,
                json={
                    "latlng": {"data": [[0.12, 0.4], [0.125, 0.405], [0.13, 0.41]]},
                    "time": {"data": [0, 60, 120]},
                    "altitude": {"data": [2000.0, 2050.0, 2110.0]},
                    "heartrate": {"data": [140, 155, 162]},
                },
            )
        if path == "/api/v3/activities/104":
            return httpx.Response(
                200,
                json={"id": 104, "name": "Corrupt Empty Stream", "sport_type": "Hike"},
            )
        if path == "/api/v3/activities/104/streams":
            return httpx.Response(200, json={"latlng": {"data": []}})
        return httpx.Response(404, json={"message": "Not Found"})

    transport = httpx.MockTransport(strava_handler)
    with airflow_harness.session_factory() as db:
        result = sync_strava_connection(
            db=db,
            store=airflow_harness.store,
            settings=airflow_harness.settings,
            connection_id=active_conn_id,
            user_id=active_user.id,
            http_client_factory=lambda: httpx.Client(transport=transport, follow_redirects=False),
        )

    assert result == {
        "connection_id": str(active_conn_id),
        "fetched": 4,
        "skipped_duplicate": 1,
        "skipped_no_gps": 1,
        "ingested_count": 1,
        "failed_count": 1,
    }
    assert all(h == "Bearer fresh-access-secret-tok" for h in seen_auth_headers)
    serialized = json.dumps(result)
    assert "fresh-access-secret-tok" not in serialized
    assert "fresh-refresh-secret-tok" not in serialized

    with airflow_harness.session_factory() as db:
        refreshed_conn = db.get(OAuthConnection, active_conn_id)
        assert refreshed_conn is not None
        assert (
            decrypt_secret(
                refreshed_conn.access_token_enc,
                key,
                aad=f"oauth:{active_user.id}:strava".encode(),
            )
            == "fresh-access-secret-tok"
        )
        assert (
            decrypt_secret(
                refreshed_conn.refresh_token_enc,
                key,
                aad=f"oauth:{active_user.id}:strava".encode(),
            )
            == "fresh-refresh-secret-tok"
        )

        auto_proj = db.scalar(
            select(Project).where(
                Project.owner_user_id == active_user.id,
                Project.title == "Strava Auto-Sync",
            )
        )
        assert auto_proj is not None
        synced_stage = db.scalar(
            select(Stage).where(
                Stage.project_id == auto_proj.id,
                Stage.strava_activity_id == 103,
            )
        )
        assert synced_stage is not None
        assert object_exists(airflow_harness.store, synced_stage.bronze_object_key)
        assert object_exists(airflow_harness.store, synced_stage.silver_object_key)
        assert object_exists(
            airflow_harness.store, stage_lod_cache_key(auto_proj.id, synced_stage.id)
        )

        audit = db.scalar(
            select(AuditEvent).where(AuditEvent.event_type == "stage.strava_auto_synced")
        )
        assert audit is not None

    agg = summarize_strava_sync([result])
    assert agg == {
        "connections_processed": 1,
        "fetched": 4,
        "skipped_duplicate": 1,
        "skipped_no_gps": 1,
        "ingested_count": 1,
        "failed_count": 1,
    }


def test_maintenance_reaper_reconciliation_and_parquet_audit(
    airflow_harness: AirflowTaskHarness,
) -> None:
    user = airflow_harness.create_user("ops@example.com")
    proj = airflow_harness.create_project(user.id, "Ops Project")
    stage = airflow_harness.ingest_sample_stage(proj, name="Healthy Stage")

    now = datetime.now(UTC)
    expired_render_key = "outputs/expired.mp4"
    active_render_key = "outputs/active.mp4"
    airflow_harness.store.put_bytes(expired_render_key, b"old-mp4")
    airflow_harness.store.put_bytes(active_render_key, b"good-mp4")

    with airflow_harness.session_factory() as db:
        sess = SessionRecord(
            user_id=user.id,
            token_hash="a" * 64,
            csrf_token="csrf",
            expires_at=now - timedelta(hours=1),
        )
        db.add(sess)
        db.flush()
        db.add(
            OAuthState(
                user_id=user.id,
                session_id=sess.id,
                provider="strava",
                state_hash="b" * 64,
                code_verifier_enc="v1:test",
                expires_at=now - timedelta(minutes=5),
            )
        )
        db.add(
            RateLimitRecord(
                bucket_key="login:old",
                window_start=now - timedelta(hours=48),
                request_count=3,
                updated_at=now - timedelta(hours=48),
            )
        )
        db.add(
            RenderJob(
                project_id=proj.id,
                owner_user_id=user.id,
                idempotency_key="expired-job",
                idempotency_hash="c" * 64,
                spec_json={"version": 2},
                status="succeeded",
                output_object_key=expired_render_key,
                expires_at=now - timedelta(hours=1),
            )
        )
        db.add(
            RenderJob(
                project_id=proj.id,
                owner_user_id=user.id,
                idempotency_key="active-job",
                idempotency_hash="d" * 64,
                spec_json={"version": 2},
                status="succeeded",
                output_object_key=active_render_key,
                expires_at=now + timedelta(days=5),
            )
        )
        db.commit()

    with airflow_harness.session_factory() as db:
        dry = run_retention_reap(db, airflow_harness.store, airflow_harness.settings, dry_run=True)
        assert dry["dry_run"] is True
        assert dry["sessions_deleted"] == 1
        assert dry["render_jobs_deleted"] == 1
        assert object_exists(airflow_harness.store, expired_render_key)

        reaped = run_retention_reap(
            db, airflow_harness.store, airflow_harness.settings, dry_run=False
        )
        assert reaped["dry_run"] is False
        assert reaped["sessions_deleted"] == 1
        assert reaped["blobs_deleted"] == 1
        assert not object_exists(airflow_harness.store, expired_render_key)
        assert object_exists(airflow_harness.store, active_render_key)

    with airflow_harness.session_factory() as db:
        clean = reconcile_postgres_and_object_store(db, airflow_harness.store)
        assert clean["missing_bronze_count"] == 0
        assert clean["missing_silver_count"] == 0
        assert clean["missing_render_count"] == 0
        assert clean["orphaned_silver_count"] == 0
        assert clean["orphaned_lod_count"] == 0

    old_orphan_key = f"silver/{proj.id}/old-orphan.lod.json.gz"
    recent_orphan_key = f"outputs/{uuid.uuid4()}.mp4"
    airflow_harness.store.put_bytes(old_orphan_key, b"stale-lod")
    airflow_harness.store.put_bytes(recent_orphan_key, b"recent-mp4")
    old_ts = (now - timedelta(hours=48)).timestamp()
    old_path = airflow_harness.store.resolve_existing_path(old_orphan_key)
    os.utime(old_path, (old_ts, old_ts))

    with airflow_harness.session_factory() as db:
        rec = reconcile_postgres_and_object_store(
            db,
            airflow_harness.store,
            delete_orphans=True,
            orphan_min_age_hours=24,
            now=now,
        )
        assert rec["orphaned_lod_count"] == 1
        assert rec["orphaned_outputs_count"] == 1
        assert rec["deleted_orphans_count"] == 1
        assert rec["skipped_recent_orphans_count"] == 1
        assert not object_exists(airflow_harness.store, old_orphan_key)
        assert object_exists(airflow_harness.store, recent_orphan_key)

    with airflow_harness.session_factory() as db:
        ok_audit = validate_silver_parquet_metadata(db, airflow_harness.store)
        assert ok_audit == {
            "checked_stages": 1,
            "valid_stages": 1,
            "corrupt_count": 0,
            "corrupt_stages": [],
        }

    pq_path = airflow_harness.store.resolve_existing_path(stage.silver_object_key)
    table = pq.read_table(pq_path)
    truncated = pa.Table.from_batches(table.slice(0, 1).to_batches(), schema=table.schema)
    pq.write_table(truncated, pq_path)

    with airflow_harness.session_factory() as db:
        with pytest.raises(SilverAuditError, match="validation failed"):
            validate_silver_parquet_metadata(db, airflow_harness.store, fail_on_corrupt=True)

        audit_row = db.scalar(
            select(AuditEvent).where(AuditEvent.event_type == "platform.audit_completed")
        )
        assert audit_row is not None

    airflow_harness.store.delete(stage.silver_object_key)
    with airflow_harness.session_factory() as db:
        with pytest.raises(ReconciliationError, match="missing required object"):
            reconcile_postgres_and_object_store(db, airflow_harness.store, fail_on_missing=True)


class _CapturedDbtCall(Exception):
    pass


def _summit_names_loader(tmp_path: Path) -> SummitNamesLoader:
    names_file = tmp_path / "published" / "summit_names.parquet"
    names_file.parent.mkdir()
    pq.write_table(
        pa.table(
            {
                "osm_id": pa.array([1], type=pa.int64()),
                "name": ["Colle Esempio"],
                "kind": ["pass"],
                "lat": [46.0],
                "lon": [10.0],
                "ele_m": pa.array([None], type=pa.float64()),
            }
        ),
        names_file,
    )
    data = names_file.read_bytes()
    pointer = {
        "schema_version": 1,
        "current_build_id": "2026-11-30",
        "pmtiles_key": "builds/2026-11-30/marked-trails.pmtiles",
        "summit_names_key": "builds/2026-11-30/summit_names.parquet",
        "summit_names_size_bytes": len(data),
        "summit_names_sha256": hashlib.sha256(data).hexdigest(),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/current.json"):
            return httpx.Response(200, content=json.dumps(pointer).encode())
        return httpx.Response(200, content=data)

    return SummitNamesLoader(
        "https://trails.example.test/marked-trails",
        cache_dir=tmp_path / "names-cache",
        transport=httpx.MockTransport(handler),
    )


def _materialize_capturing_dbt_vars(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, summit_names: SummitNamesLoader | None
) -> dict[str, Any]:
    fake_store = FakeObjectStore()
    df, _ = build_silver_dataframe(parse_gpx_bytes(SAMPLE_GPX), trip_id="proj", stage_id="stage")
    pq_path = write_silver_parquet(df, tmp_path / "stage.parquet")
    fake_store.put_bytes("silver/proj/stage.parquet", pq_path.read_bytes())
    captured: dict[str, Any] = {}

    def _fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        raise _CapturedDbtCall

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake_run)
    with _db_session_with_stage() as db:
        with pytest.raises(_CapturedDbtCall):
            materialize_gold_marts(
                db, fake_store, GOLD_USER, gold_dir=tmp_path / "gold", summit_names=summit_names
            )
    return captured


def test_dbt_gold_task_passes_the_summit_names_file_to_dbt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured = _materialize_capturing_dbt_vars(
        monkeypatch, tmp_path, _summit_names_loader(tmp_path)
    )
    assert captured["summit_names_path"] == (
        tmp_path / "names-cache" / "2026-11-30" / "summit_names.parquet"
    )


def test_dbt_gold_task_passes_the_summit_names_build_id_to_dbt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured = _materialize_capturing_dbt_vars(
        monkeypatch, tmp_path, _summit_names_loader(tmp_path)
    )
    assert captured["summit_names_build_id"] == "2026-11-30"


def test_dbt_gold_task_without_summit_names_passes_no_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("MARKED_TRAILS_BASE_URL", raising=False)
    captured = _materialize_capturing_dbt_vars(monkeypatch, tmp_path, None)
    assert captured["summit_names_path"] is None
    assert captured["summit_names_build_id"] is None


def _unreachable_summit_names_loader(tmp_path: Path) -> SummitNamesLoader:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    return SummitNamesLoader(
        "https://trails.example.test/marked-trails",
        cache_dir=tmp_path / "names-cache",
        transport=httpx.MockTransport(refuse),
    )


def test_dbt_gold_task_keeps_the_stored_names_when_no_build_can_be_loaded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    captured = _materialize_capturing_dbt_vars(
        monkeypatch, tmp_path, _unreachable_summit_names_loader(tmp_path)
    )
    assert captured["summit_names_keep_stored"] is True
    assert captured["summit_names_path"] is None
    assert any(
        r.levelname == "WARNING" and "Summit Names" in r.getMessage() for r in caplog.records
    )


def test_dbt_gold_task_replaces_the_stored_names_when_a_build_is_loaded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured = _materialize_capturing_dbt_vars(
        monkeypatch, tmp_path, _summit_names_loader(tmp_path)
    )
    assert captured["summit_names_keep_stored"] is False


def _write_schema_info(db_path: Path, version: int | None = None) -> None:
    """Create `gold_schema_info` with `version`, defaulting to the dbt project's version."""
    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            "CREATE OR REPLACE TABLE gold_schema_info AS "
            "SELECT ?::INTEGER AS schema_version, now()::TIMESTAMP AS built_at",
            [_dbt_gold_schema_version(None) if version is None else version],
        )
    finally:
        con.close()


def _write_minimal_marts(
    db_path: Path, stages: int = 1, *, schema_version: int | None = None
) -> None:
    """Create the smallest mart set that passes `validate_gold_marts` for `stages` stages."""
    con = duckdb.connect(str(db_path))
    try:
        con.execute(
            "CREATE OR REPLACE TABLE mart_stage_summary AS SELECT 1::BIGINT AS point_count, "
            "1.0 AS total_distance_m, 0.0 AS elevation_gain_m, 0.0 AS elevation_loss_m, "
            "0.0 AS moving_seconds, 0.0 AS elapsed_seconds FROM range(?)",
            [stages],
        )
        con.execute(
            "CREATE OR REPLACE TABLE mart_trip_daily_summary AS "
            f"SELECT {stages}::BIGINT AS stage_count, {stages}::BIGINT AS total_points, "
            f"{stages}.0 AS total_distance_m, 0.0 AS total_elevation_gain_m, "
            "0.0 AS total_elevation_loss_m, 0.0 AS total_moving_seconds, "
            "0.0 AS total_elapsed_seconds"
        )
        for table in (
            "fct_climbs",
            "fct_splits",
            "fct_dwell_stops",
            "mart_stage_geo_context",
            "mart_user_career_summary",
            "mart_spatial_coverage_h3",
        ):
            con.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT 1 AS x")
    finally:
        con.close()
    _write_schema_info(db_path, schema_version)


def _materialize_with_failing_incremental(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    summit_names: SummitNamesLoader,
    failures: tuple[DbtNodeFailure, ...] = (),
    seeded: bytes | None = None,
) -> list[dict[str, Any]]:
    fake_store = FakeObjectStore()
    df, _ = build_silver_dataframe(parse_gpx_bytes(SAMPLE_GPX), trip_id="proj", stage_id="stage")
    pq_path = write_silver_parquet(df, tmp_path / "stage.parquet")
    fake_store.put_bytes("silver/proj/stage.parquet", pq_path.read_bytes())
    gold_dir = tmp_path / "gold"
    user_gold_dir(gold_dir, GOLD_USER).mkdir(parents=True)
    if seeded is None:
        _write_schema_info(user_gold_db_path(gold_dir, GOLD_USER))
    else:
        (user_gold_db_path(gold_dir, GOLD_USER)).write_bytes(seeded)
    calls: list[dict[str, Any]] = []

    def _fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        if not kwargs.get("full_refresh"):
            raise DbtBuildError("incremental failed", returncode=1, failures=failures)
        _write_minimal_marts(Path(args[1]) / "trip_analytics.duckdb")
        return {}

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake_run)
    with _db_session_with_stage() as db:
        materialize_gold_marts(
            db, fake_store, GOLD_USER, gold_dir=gold_dir, summit_names=summit_names
        )
    return calls


def test_dbt_gold_task_reraises_a_failed_incremental_run_while_names_are_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(DbtBuildError, match="incremental failed"):
        _materialize_with_failing_incremental(
            monkeypatch, tmp_path, _unreachable_summit_names_loader(tmp_path), seeded=b"existing"
        )
    assert (user_gold_db_path(tmp_path / "gold", GOLD_USER)).read_bytes() == b"existing"


def test_dbt_gold_task_still_falls_back_to_a_full_refresh_when_a_build_is_loaded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    drift = DbtNodeFailure("model.trip_telemetry_gold.fct_splits", "error", "Binder Error: x")
    calls = _materialize_with_failing_incremental(
        monkeypatch, tmp_path, _summit_names_loader(tmp_path), (drift,)
    )
    assert [bool(call.get("full_refresh")) for call in calls] == [False, True]


def test_dbt_gold_task_falls_back_to_one_full_refresh_for_an_unusable_seeded_db(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    drift = DbtNodeFailure(
        "model.trip_telemetry_gold.fct_splits",
        "error",
        "Binder Error: table fct_splits has 12 columns but 13 values were supplied",
    )
    with caplog.at_level("WARNING"):
        calls = _materialize_with_failing_incremental(
            monkeypatch, tmp_path, _summit_names_loader(tmp_path), (drift,)
        )
    assert [bool(call.get("full_refresh")) for call in calls] == [False, True]
    assert any(
        r.levelname == "WARNING"
        and "full refresh" in r.getMessage()
        and drift.unique_id in r.getMessage()
        and "Binder Error: table fct_splits has 12 columns" in r.getMessage()
        for r in caplog.records
    )


def _seeded_bytes(tmp_path: Path, version: int | None) -> bytes:
    path = tmp_path / "seed-source.duckdb"
    if version is None:
        duckdb.connect(str(path)).close()
    else:
        _write_schema_info(path, version)
    return path.read_bytes()


@pytest.mark.parametrize("pending", [False, True], ids=["names-loaded", "names-pending"])
@pytest.mark.parametrize("stale", ["missing", "lower", "higher"])
def test_dbt_gold_task_forces_a_full_refresh_when_the_seeded_schema_version_differs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stale: str, pending: bool
) -> None:
    current = _dbt_gold_schema_version(None)
    version = {"missing": None, "lower": current - 1, "higher": current + 1}[stale]
    loader = (
        _unreachable_summit_names_loader(tmp_path) if pending else _summit_names_loader(tmp_path)
    )
    calls = _materialize_with_failing_incremental(
        monkeypatch, tmp_path, loader, seeded=_seeded_bytes(tmp_path, version)
    )
    assert [bool(call.get("full_refresh")) for call in calls] == [True]


def test_dbt_gold_task_gives_a_forced_full_refresh_the_long_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _materialize_with_failing_incremental(
        monkeypatch, tmp_path, _summit_names_loader(tmp_path), seeded=_seeded_bytes(tmp_path, None)
    )
    assert [call.get("timeout_seconds") for call in calls] == [GOLD_FULL_REFRESH_TIMEOUT_SECONDS]


def test_dbt_gold_task_gives_the_drift_fallback_full_refresh_the_long_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    drift = DbtNodeFailure("model.trip_telemetry_gold.fct_splits", "error", "Binder Error: x")
    calls = _materialize_with_failing_incremental(
        monkeypatch, tmp_path, _summit_names_loader(tmp_path), (drift,)
    )
    assert [call.get("timeout_seconds") for call in calls] == [
        120.0,
        GOLD_FULL_REFRESH_TIMEOUT_SECONDS,
    ]


def test_dbt_gold_task_keeps_the_incremental_run_when_the_seeded_version_matches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(DbtBuildError, match="incremental failed"):
        _materialize_with_failing_incremental(
            monkeypatch,
            tmp_path,
            _unreachable_summit_names_loader(tmp_path),
            seeded=_seeded_bytes(tmp_path, _dbt_gold_schema_version(None)),
        )


@pytest.mark.parametrize("stale", ["missing", "lower", "higher"])
def test_validate_gold_db_rejects_a_schema_version_mismatch(tmp_path: Path, stale: str) -> None:
    current = _dbt_gold_schema_version(None)
    db = tmp_path / "gold.duckdb"
    _write_minimal_marts(db, schema_version=current)
    assert _validate_gold_db(db, expected_stage_count=1)["validated"] is True
    con = duckdb.connect(str(db))
    try:
        if stale == "missing":
            con.execute("DROP TABLE gold_schema_info")
        else:
            con.execute(
                "UPDATE gold_schema_info SET schema_version = ?",
                [current - 1 if stale == "lower" else current + 1],
            )
    finally:
        con.close()
    with pytest.raises(ValueError, match="gold_schema_info|schema version"):
        _validate_gold_db(db, expected_stage_count=1)


def test_dbt_gold_task_reraises_a_failure_before_any_node_ran_without_a_full_refresh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_store = FakeObjectStore()
    df, _ = build_silver_dataframe(parse_gpx_bytes(SAMPLE_GPX), trip_id="proj", stage_id="stage")
    pq_path = write_silver_parquet(df, tmp_path / "stage.parquet")
    fake_store.put_bytes("silver/proj/stage.parquet", pq_path.read_bytes())
    gold_dir = tmp_path / "gold"
    user_gold_dir(gold_dir, GOLD_USER).mkdir(parents=True)
    _write_schema_info(user_gold_db_path(gold_dir, GOLD_USER))
    calls: list[dict[str, Any]] = []

    def _fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        raise DbtBuildError("Compilation Error in model m", returncode=2, failures=())

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake_run)
    with _db_session_with_stage() as db:
        with pytest.raises(DbtBuildError, match="Compilation Error"):
            materialize_gold_marts(
                db,
                fake_store,
                GOLD_USER,
                gold_dir=gold_dir,
                summit_names=_summit_names_loader(tmp_path),
            )
    assert [bool(call.get("full_refresh")) for call in calls] == [False]


def test_dbt_gold_task_runs_one_full_refresh_when_the_seeded_db_cannot_be_opened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING"):
        calls = _materialize_with_failing_incremental(
            monkeypatch, tmp_path, _summit_names_loader(tmp_path), seeded=b"not a duckdb file"
        )
    assert [bool(call.get("full_refresh")) for call in calls] == [True]
    assert any(
        r.levelname == "WARNING"
        and "Seeded Gold DuckDB" in r.getMessage()
        and "not" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.parametrize(
    "failure",
    [
        DbtNodeFailure(
            "test.trip_telemetry_gold.not_null_stg_telemetry_points_lat.abc",
            "fail",
            "Got 3 results, configured to fail if != 0",
        ),
        DbtNodeFailure(
            "model.trip_telemetry_gold.mart_stage_summary",
            "error",
            "Out of Range Error: Overflow in multiplication",
        ),
    ],
)
def test_dbt_gold_task_propagates_data_test_and_model_failures_without_a_full_refresh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: DbtNodeFailure
) -> None:
    fake_store = FakeObjectStore()
    df, _ = build_silver_dataframe(parse_gpx_bytes(SAMPLE_GPX), trip_id="proj", stage_id="stage")
    pq_path = write_silver_parquet(df, tmp_path / "stage.parquet")
    fake_store.put_bytes("silver/proj/stage.parquet", pq_path.read_bytes())
    gold_dir = tmp_path / "gold"
    user_gold_dir(gold_dir, GOLD_USER).mkdir(parents=True)
    _write_schema_info(user_gold_db_path(gold_dir, GOLD_USER))
    calls: list[dict[str, Any]] = []

    def _fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        raise DbtBuildError(
            f"dbt build failed (exit 1), failing nodes: {failure.unique_id}",
            returncode=1,
            failures=(failure,),
        )

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake_run)
    with _db_session_with_stage() as db:
        with pytest.raises(DbtBuildError, match=re.escape(failure.unique_id)):
            materialize_gold_marts(
                db,
                fake_store,
                GOLD_USER,
                gold_dir=gold_dir,
                summit_names=_summit_names_loader(tmp_path),
            )
    assert len(calls) == 1
    assert not calls[0].get("full_refresh")
    assert (user_gold_db_path(gold_dir, GOLD_USER)).is_file()


@pytest.mark.parametrize("break_with", ["missing_tables", "negative_distance"])
def test_dbt_gold_task_keeps_the_previous_db_when_the_built_db_fails_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, break_with: str
) -> None:
    fake_store = FakeObjectStore()
    df, _ = build_silver_dataframe(parse_gpx_bytes(SAMPLE_GPX), trip_id="proj", stage_id="stage")
    pq_path = write_silver_parquet(df, tmp_path / "stage.parquet")
    fake_store.put_bytes("silver/proj/stage.parquet", pq_path.read_bytes())
    gold_dir = tmp_path / "gold"
    user_gold_dir(gold_dir, GOLD_USER).mkdir(parents=True)
    target = user_gold_db_path(gold_dir, GOLD_USER)
    previous = duckdb.connect(str(target))
    previous.execute("CREATE TABLE previous_marker AS SELECT 1 AS id")
    previous.close()
    before = target.read_bytes()

    def _fake_run(silver_glob: str, gold_dir: Path, **kwargs: Any) -> dict[str, Any]:
        con = duckdb.connect(str(gold_dir / "trip_analytics.duckdb"))
        try:
            if break_with == "missing_tables":
                con.execute("CREATE TABLE mart_stage_summary AS SELECT 1 AS point_count")
            else:
                con.execute(
                    "CREATE OR REPLACE TABLE mart_trip_daily_summary AS SELECT 1::BIGINT AS "
                    "stage_count, 1::BIGINT AS total_points, -1.0 AS total_distance_m, "
                    "0.0 AS total_elevation_gain_m, 0.0 AS total_elevation_loss_m, "
                    "0.0 AS total_moving_seconds, 0.0 AS total_elapsed_seconds"
                )
                for table in (
                    "fct_climbs",
                    "fct_splits",
                    "fct_dwell_stops",
                    "mart_stage_geo_context",
                    "mart_user_career_summary",
                    "mart_spatial_coverage_h3",
                ):
                    con.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT 1 AS x")
                con.execute(
                    "CREATE OR REPLACE TABLE mart_stage_summary AS SELECT 1::BIGINT AS "
                    "point_count, -1.0 AS total_distance_m, 0.0 AS elevation_gain_m, "
                    "0.0 AS elevation_loss_m, 0.0 AS moving_seconds, 0.0 AS elapsed_seconds"
                )
        finally:
            con.close()
        return {}

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake_run)
    with _db_session_with_stage() as db:
        with pytest.raises(ValueError, match="missing required mart tables|invalid/negative"):
            materialize_gold_marts(
                db,
                fake_store,
                GOLD_USER,
                gold_dir=gold_dir,
                summit_names=_summit_names_loader(tmp_path),
            )

    assert target.read_bytes() == before
    assert sorted(p.name for p in gold_dir.iterdir() if p.name.startswith(".trip_analytics")) == []
    assert not any(key.startswith("gold/") for key in fake_store.blobs)


@pytest.mark.parametrize("exc_type", [AirflowTaskTimeout, AirflowTaskTerminated, KeyboardInterrupt])
def test_dbt_gold_task_removes_the_staged_candidate_when_validation_is_interrupted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, exc_type: type[BaseException]
) -> None:
    fake_store = FakeObjectStore()
    df, _ = build_silver_dataframe(parse_gpx_bytes(SAMPLE_GPX), trip_id="proj", stage_id="stage")
    pq_path = write_silver_parquet(df, tmp_path / "stage.parquet")
    fake_store.put_bytes("silver/proj/stage.parquet", pq_path.read_bytes())
    gold_dir = tmp_path / "gold"
    user_gold_dir(gold_dir, GOLD_USER).mkdir(parents=True)

    def _fake_run(silver_glob: str, out_dir: Path, **kwargs: Any) -> dict[str, Any]:
        _write_minimal_marts(out_dir / "trip_analytics.duckdb")
        return {}

    def _interrupted(*args: Any, **kwargs: Any) -> None:
        raise exc_type("simulated")

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake_run)
    monkeypatch.setattr("trip_airflow.dbt_gold._validate_gold_db", _interrupted)
    with _db_session_with_stage() as db:
        with pytest.raises(exc_type):
            materialize_gold_marts(
                db,
                fake_store,
                GOLD_USER,
                gold_dir=gold_dir,
                summit_names=_summit_names_loader(tmp_path),
            )

    assert sorted(p.name for p in gold_dir.iterdir() if p.name.startswith(".trip_analytics")) == []


_TWO_POINT_GPX = b"""<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="pytest" xmlns="http://www.topografix.com/GPX/1/1">
  <trk>
    <name>Trimmed Stage</name>
    <trkseg>
      <trkpt lat="0.1000" lon="0.2000">
        <ele>1200.0</ele>
        <time>2000-01-01T08:00:00Z</time>
      </trkpt>
      <trkpt lat="0.1020" lon="0.2020">
        <ele>1240.0</ele>
        <time>2000-01-01T08:02:00Z</time>
      </trkpt>
    </trkseg>
  </trk>
</gpx>"""


def test_dbt_gold_pipeline_stages_only_active_stage_silver_key_after_trim(
    airflow_harness: AirflowTaskHarness,
    tmp_path: Path,
) -> None:
    user = airflow_harness.create_user("trim-gold@example.com")
    proj = airflow_harness.create_project(user.id, "Trim Gold Tour")
    stage = airflow_harness.ingest_sample_stage(proj, name="Trimmed Stage")
    old_key = stage.silver_object_key
    assert stage.point_count == 3

    trimmed_df, _ = build_silver_dataframe(
        parse_gpx_bytes(_TWO_POINT_GPX), trip_id=str(proj.id), stage_id=str(stage.id)
    )
    trimmed_pq = write_silver_parquet(trimmed_df, tmp_path / "trimmed.parquet")
    new_key = f"silver/{proj.id}/{stage.id}_deadbeef.parquet"
    airflow_harness.store.put_bytes(new_key, trimmed_pq.read_bytes())

    vault_id = uuid.uuid4()
    vault_silver_key = f"silver/{vault_id}/{uuid.uuid4()}.parquet"
    vault_df, _ = build_silver_dataframe(
        parse_gpx_bytes(SAMPLE_GPX), trip_id=str(vault_id), stage_id=str(vault_id)
    )
    vault_pq = write_silver_parquet(vault_df, tmp_path / "vault.parquet")
    airflow_harness.store.put_bytes(vault_silver_key, vault_pq.read_bytes())

    with airflow_harness.session_factory() as db:
        stage_row = db.get(Stage, stage.id)
        assert stage_row is not None
        stage_row.silver_object_key = new_key
        stage_row.point_count = 2
        db.add(
            VaultActivity(
                id=vault_id,
                user_id=user.id,
                source_provider="strava",
                external_activity_id="vault-999",
                name="Standalone Library Ride",
                started_at=datetime.now(UTC),
                local_date=datetime.now(UTC).date(),
                silver_object_key=vault_silver_key,
            )
        )
        db.commit()

    # Superseded Silver file remains in object store to simulate a failed best-effort delete.
    assert object_exists(airflow_harness.store, old_key)
    assert object_exists(airflow_harness.store, new_key)

    with airflow_harness.session_factory() as db:
        discovered = discover_silver_parquets(db)
        assert discovered == {"silver_count": 1, "stage_ids_count": 1, "project_ids_count": 1}

        mat = materialize_gold_marts(
            db, airflow_harness.store, user.id, gold_dir=airflow_harness.gold_dir
        )
    assert mat["silver_count"] == 1

    con = duckdb.connect(str(user_gold_db_path(airflow_harness.gold_dir, user.id)), read_only=True)
    try:
        rows = con.execute("SELECT stage_id, point_count FROM mart_stage_summary").fetchall()
        daily = con.execute(
            "SELECT stage_count, total_points FROM mart_trip_daily_summary"
        ).fetchall()
    finally:
        con.close()

    assert rows == [(str(stage.id), 2)]
    assert daily == [(1, 2)]


def test_dbt_gold_pipeline_ignores_newer_uncommitted_silver_orphan(
    airflow_harness: AirflowTaskHarness,
    tmp_path: Path,
) -> None:
    user = airflow_harness.create_user("crash-gold@example.com")
    proj = airflow_harness.create_project(user.id, "Crash Gold Tour")
    stage = airflow_harness.ingest_sample_stage(proj, name="Committed Stage")
    assert stage.point_count == 3

    uncommitted_df, _ = build_silver_dataframe(
        parse_gpx_bytes(_TWO_POINT_GPX), trip_id=str(proj.id), stage_id=str(stage.id)
    )
    uncommitted_pq = write_silver_parquet(uncommitted_df, tmp_path / "uncommitted.parquet")
    orphan_key = f"silver/{proj.id}/{stage.id}_cafebabe.parquet"
    airflow_harness.store.put_bytes(orphan_key, uncommitted_pq.read_bytes())

    with airflow_harness.session_factory() as db:
        discovered = discover_silver_parquets(db)
        assert discovered == {"silver_count": 1, "stage_ids_count": 1, "project_ids_count": 1}

        mat = materialize_gold_marts(
            db, airflow_harness.store, user.id, gold_dir=airflow_harness.gold_dir
        )
    assert mat["silver_count"] == 1

    con = duckdb.connect(str(user_gold_db_path(airflow_harness.gold_dir, user.id)), read_only=True)
    try:
        rows = con.execute("SELECT stage_id, point_count FROM mart_stage_summary").fetchall()
    finally:
        con.close()

    assert rows == [(str(stage.id), 3)]


def test_dbt_gold_pipeline_sweeps_stale_silver_cache_files_on_key_rotation(
    airflow_harness: AirflowTaskHarness,
    tmp_path: Path,
) -> None:
    user = airflow_harness.create_user("cache-gold@example.com")
    proj = airflow_harness.create_project(user.id, "Cache Gold Tour")
    stage = airflow_harness.ingest_sample_stage(proj, name="Cached Stage")

    with airflow_harness.session_factory() as db:
        run1 = materialize_gold_marts(
            db, airflow_harness.store, user.id, gold_dir=airflow_harness.gold_dir
        )
    assert run1["downloaded_count"] == 1
    assert run1["cached_count"] == 0

    with airflow_harness.session_factory() as db:
        run2 = materialize_gold_marts(
            db, airflow_harness.store, user.id, gold_dir=airflow_harness.gold_dir
        )
    assert run2["downloaded_count"] == 0
    assert run2["cached_count"] == 1

    stray_cache_file = (
        user_silver_cache_dir(airflow_harness.gold_dir, user.id)
        / str(proj.id)
        / f"{stage.id}_stalehex.parquet"
    )
    stray_cache_file.write_bytes(airflow_harness.store.get_bytes(stage.silver_object_key))

    trimmed_df, _ = build_silver_dataframe(
        parse_gpx_bytes(_TWO_POINT_GPX), trip_id=str(proj.id), stage_id=str(stage.id)
    )
    trimmed_pq = write_silver_parquet(trimmed_df, tmp_path / "rotated.parquet")
    rotated_key = f"silver/{proj.id}/{stage.id}_1234abcd.parquet"
    airflow_harness.store.put_bytes(rotated_key, trimmed_pq.read_bytes())

    with airflow_harness.session_factory() as db:
        stage_row = db.get(Stage, stage.id)
        assert stage_row is not None
        stage_row.silver_object_key = rotated_key
        stage_row.point_count = 2
        db.commit()

    with airflow_harness.session_factory() as db:
        run3 = materialize_gold_marts(
            db, airflow_harness.store, user.id, gold_dir=airflow_harness.gold_dir
        )
    assert run3["downloaded_count"] == 1
    assert run3["cached_count"] == 0
    assert not stray_cache_file.exists()

    con = duckdb.connect(str(user_gold_db_path(airflow_harness.gold_dir, user.id)), read_only=True)
    try:
        rows = con.execute("SELECT stage_id, point_count FROM mart_stage_summary").fetchall()
    finally:
        con.close()

    assert rows == [(str(stage.id), 2)]


def test_dbt_gold_pipeline_handles_legacy_byte_copied_library_stage_with_source(
    airflow_harness: AirflowTaskHarness,
) -> None:
    user = airflow_harness.create_user("legacy-copy@example.com")
    proj_src = airflow_harness.create_project(user.id, "Source Trip")
    src_stage = airflow_harness.ingest_sample_stage(proj_src, name="Source Stage")
    src_silver_bytes = airflow_harness.store.get_bytes(src_stage.silver_object_key)

    proj_copy = airflow_harness.create_project(user.id, "Copied Trip")
    copy_stage_id = uuid.uuid4()
    copy_silver_key = f"silver/{proj_copy.id}/{copy_stage_id}.parquet"
    airflow_harness.store.put_bytes(copy_silver_key, src_silver_bytes)

    with airflow_harness.session_factory() as db:
        db.add(
            Stage(
                id=copy_stage_id,
                project_id=proj_copy.id,
                source_type=src_stage.source_type,
                name="Copied Stage",
                stage_order=1,
                day_index=1,
                bronze_object_key=f"bronze/{proj_copy.id}/{copy_stage_id}.gpx",
                silver_object_key=copy_silver_key,
                point_count=src_stage.point_count,
                distance_m=src_stage.distance_m,
            )
        )
        db.commit()

    with airflow_harness.session_factory() as db:
        discovered = discover_silver_parquets(db)
        assert discovered == {
            "silver_count": 2,
            "stage_ids_count": 2,
            "project_ids_count": 2,
        }
        mat = materialize_gold_marts(
            db, airflow_harness.store, user.id, gold_dir=airflow_harness.gold_dir
        )

    assert mat["status"] == "success"
    assert mat["silver_count"] == 2
    assert mat["stage_ids_count"] == 2

    validated = validate_gold_marts(
        user_id=user.id, gold_dir=airflow_harness.gold_dir, expected_stage_count=2
    )
    assert validated["validated"] is True
    assert validated["stage_count"] == 2

    con = duckdb.connect(str(user_gold_db_path(airflow_harness.gold_dir, user.id)), read_only=True)
    try:
        rows = sorted(con.execute("SELECT trip_id, stage_id FROM mart_stage_summary").fetchall())
    finally:
        con.close()

    assert rows == sorted(
        [
            (str(proj_src.id), str(src_stage.id)),
            (str(proj_copy.id), str(copy_stage_id)),
        ]
    )

    staged_copy_path = (
        user_silver_cache_dir(airflow_harness.gold_dir, user.id)
        / str(proj_copy.id)
        / f"{copy_stage_id}.parquet"
    )
    staged_meta = pq.read_schema(staged_copy_path).metadata
    assert staged_meta is not None
    assert b"geo" in staged_meta
    assert airflow_harness.store.get_bytes(src_stage.silver_object_key) == src_silver_bytes


def test_dbt_gold_pipeline_invalidates_legacy_unversioned_silver_cache_manifest(
    airflow_harness: AirflowTaskHarness,
) -> None:
    user = airflow_harness.create_user("legacy-manifest@example.com")
    proj_src = airflow_harness.create_project(user.id, "Manifest Source")
    src_stage = airflow_harness.ingest_sample_stage(proj_src, name="Manifest Stage")
    src_silver_bytes = airflow_harness.store.get_bytes(src_stage.silver_object_key)

    proj_copy = airflow_harness.create_project(user.id, "Manifest Copy")
    copy_stage_id = uuid.uuid4()
    copy_silver_key = f"silver/{proj_copy.id}/{copy_stage_id}.parquet"
    airflow_harness.store.put_bytes(copy_silver_key, src_silver_bytes)

    with airflow_harness.session_factory() as db:
        db.add(
            Stage(
                id=copy_stage_id,
                project_id=proj_copy.id,
                source_type=src_stage.source_type,
                name="Copied Manifest Stage",
                stage_order=1,
                day_index=1,
                bronze_object_key=f"bronze/{proj_copy.id}/{copy_stage_id}.gpx",
                silver_object_key=copy_silver_key,
                point_count=src_stage.point_count,
                distance_m=src_stage.distance_m,
            )
        )
        db.commit()

    cache_dir = user_silver_cache_dir(airflow_harness.gold_dir, user.id)
    src_rel = f"{proj_src.id}/{src_stage.id}.parquet"
    copy_rel = f"{proj_copy.id}/{copy_stage_id}.parquet"
    (cache_dir / src_rel).parent.mkdir(parents=True, exist_ok=True)
    (cache_dir / copy_rel).parent.mkdir(parents=True, exist_ok=True)
    (cache_dir / src_rel).write_bytes(src_silver_bytes)
    (cache_dir / copy_rel).write_bytes(src_silver_bytes)

    tokens: dict[str, str] = {}
    for info in airflow_harness.store.iter_objects("silver/"):
        if info.key in {src_stage.silver_object_key, copy_silver_key}:
            lm_str = info.last_modified.isoformat() if info.last_modified is not None else ""
            if info.etag is not None:
                tokens[info.key] = f"{info.etag}:{info.size}:{lm_str}"
            elif lm_str:
                tokens[info.key] = f"{info.size}:{lm_str}"

    legacy_manifest = {
        src_rel: f"{src_stage.silver_object_key}|{tokens[src_stage.silver_object_key]}",
        copy_rel: f"{copy_silver_key}|{tokens[copy_silver_key]}",
    }
    (cache_dir / ".silver_cache_manifest.json").write_text(
        json.dumps(legacy_manifest, sort_keys=True),
        encoding="utf-8",
    )

    with airflow_harness.session_factory() as db:
        run1 = materialize_gold_marts(
            db, airflow_harness.store, user.id, gold_dir=airflow_harness.gold_dir
        )
    assert run1["downloaded_count"] == 2
    assert run1["cached_count"] == 0

    validated = validate_gold_marts(
        user_id=user.id, gold_dir=airflow_harness.gold_dir, expected_stage_count=2
    )
    assert validated["validated"] is True
    assert validated["stage_count"] == 2

    with airflow_harness.session_factory() as db:
        run2 = materialize_gold_marts(
            db, airflow_harness.store, user.id, gold_dir=airflow_harness.gold_dir
        )
    assert run2["downloaded_count"] == 0
    assert run2["cached_count"] == 2


def test_dbt_gold_pipeline_sweeps_leftover_staging_temp_files(
    airflow_harness: AirflowTaskHarness,
) -> None:
    user = airflow_harness.create_user("sweep-tmp@example.com")
    project = airflow_harness.create_project(user.id, "Sweep Trip")
    stage = airflow_harness.ingest_sample_stage(project, name="Sweep Stage")
    cache_project_dir = user_silver_cache_dir(airflow_harness.gold_dir, user.id) / str(project.id)
    cache_project_dir.mkdir(parents=True)
    leftover = cache_project_dir / f".{stage.id}.parquet.tmp.deadbeef"
    leftover.write_bytes(b"partial")

    with airflow_harness.session_factory() as db:
        materialize_gold_marts(
            db, airflow_harness.store, user.id, gold_dir=airflow_harness.gold_dir
        )

    assert not leftover.exists()
    assert (cache_project_dir / f"{stage.id}.parquet").is_file()


def test_dbt_gold_pipeline_rewrites_ids_for_a_moved_key_library_copy_and_its_source(
    airflow_harness: AirflowTaskHarness,
) -> None:
    user = airflow_harness.create_user("moved-copy@example.com")
    proj_src = airflow_harness.create_project(user.id, "Source Trip")
    src_stage = airflow_harness.ingest_sample_stage(proj_src, name="Source Stage")
    src_bytes = airflow_harness.store.get_bytes(src_stage.silver_object_key)

    proj_copy = airflow_harness.create_project(user.id, "Copied Trip")
    copy_stage_id = uuid.uuid4()
    old_key = f"silver/{proj_copy.id}/{copy_stage_id}.parquet"
    new_key = f"silver/{proj_copy.id}/{copy_stage_id}-moved.parquet"
    # Legacy byte copy: still carries the source stage's ids.
    airflow_harness.store.put_bytes(old_key, src_bytes)
    with airflow_harness.session_factory() as db:
        db.add(
            Stage(
                id=copy_stage_id,
                project_id=proj_copy.id,
                source_type=src_stage.source_type,
                name="Copied Stage",
                stage_order=1,
                day_index=1,
                bronze_object_key=f"bronze/{proj_copy.id}/{copy_stage_id}.gpx",
                silver_object_key=old_key,
                point_count=src_stage.point_count,
                distance_m=src_stage.distance_m,
            )
        )
        db.commit()

    store = airflow_harness.store
    original_get = store.get_bytes

    def get_bytes(key: str) -> bytes:
        if key == old_key:
            # The copy's key is retired between listing the refs and downloading it.
            store.put_bytes(new_key, src_bytes)
            store.delete(old_key)
            with airflow_harness.session_factory() as other:
                other.get(Stage, copy_stage_id).silver_object_key = new_key  # type: ignore[union-attr]
                other.commit()
        return original_get(key)

    store.get_bytes = get_bytes  # type: ignore[method-assign]
    with airflow_harness.session_factory() as db:
        mat = materialize_gold_marts(db, store, user.id, gold_dir=airflow_harness.gold_dir)

    assert mat["silver_count"] == 2
    assert mat["stage_ids_count"] == 2
    validated = validate_gold_marts(
        user_id=user.id, gold_dir=airflow_harness.gold_dir, expected_stage_count=2
    )
    assert validated["stage_count"] == 2
    con = duckdb.connect(str(user_gold_db_path(airflow_harness.gold_dir, user.id)), read_only=True)
    try:
        rows = sorted(con.execute("SELECT trip_id, stage_id FROM mart_stage_summary").fetchall())
    finally:
        con.close()
    assert rows == sorted(
        [(str(proj_src.id), str(src_stage.id)), (str(proj_copy.id), str(copy_stage_id))]
    )


class _RetiringStore(FakeObjectStore):
    """Fake store that runs a hook the first time a given key is requested, then reports it gone."""

    def __init__(self) -> None:
        super().__init__()
        self.on_get: dict[str, Any] = {}
        self.get_calls: list[str] = []

    def get_bytes(self, key: str) -> bytes:
        self.get_calls.append(key)
        hook = self.on_get.pop(key, None)
        if hook is not None:
            hook()
        return super().get_bytes(key)


def _materialize_with_two_stages(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    retire: Any,
    stage_count: int = 2,
) -> tuple[dict[str, Any], list[str], _RetiringStore]:
    """Stage `stage_count` stages and let `retire(engine, store, keys, stage)` race the staging."""
    store = _RetiringStore()
    proj = uuid.uuid4()
    labels = [chr(ord("a") + i) for i in range(stage_count)]
    stage_ids = {label: uuid.uuid4() for label in labels}
    stage_a = stage_ids["a"]
    keys = {label: f"silver/{proj}/{label}.parquet" for label in labels}
    for label, stage in stage_ids.items():
        df, _ = build_silver_dataframe(
            parse_gpx_bytes(SAMPLE_GPX), trip_id=str(proj), stage_id=str(stage)
        )
        path = write_silver_parquet(df, tmp_path / f"{label}.parquet")
        store.put_bytes(keys[label], path.read_bytes())
    seen: dict[str, Any] = {}

    def _fake_run(glob: str, out_dir: Path, **kwargs: Any) -> dict[str, Any]:
        files = sorted(p.name for p in Path(glob).parent.parent.rglob("*.parquet"))
        seen["files"] = files
        _write_minimal_marts(out_dir / "trip_analytics.duckdb", stages=len(files))
        return {}

    monkeypatch.setattr("trip_airflow.dbt_gold.run_dbt_gold_build", _fake_run)
    engine = create_engine("sqlite:///:memory:")
    Project.__table__.create(engine)
    Stage.__table__.create(engine)
    try:
        with Session(engine) as db:
            db.add(Project(id=proj, owner_user_id=GOLD_USER, title="Gold", settings_json={}))
            for order, (label, stage) in enumerate(stage_ids.items(), start=1):
                db.add(
                    Stage(
                        id=stage,
                        project_id=proj,
                        source_type="gpx",
                        name=label,
                        stage_order=order,
                        day_index=1,
                        bronze_object_key=f"bronze/{label}.gpx",
                        silver_object_key=keys[label],
                        point_count=3,
                        distance_m=100.0,
                    )
                )
            db.commit()
            # Stages download in id order, so any key can be the first one fetched.
            raced = False

            def race() -> None:
                nonlocal raced
                if not raced:
                    raced = True
                    retire(engine, store, keys, stage_a)

            for key in keys.values():
                store.on_get[key] = race
            result = materialize_gold_marts(
                db,
                store,
                GOLD_USER,
                gold_dir=tmp_path / "gold",
                summit_names=_summit_names_loader(tmp_path),
            )
    finally:
        engine.dispose()
    return result, seen["files"], store


def _set_key(engine: Any, stage_id: uuid.UUID, key: str | None) -> None:
    with Session(engine) as other:
        if key is None:
            other.delete(other.get(Stage, stage_id))
        else:
            other.get(Stage, stage_id).silver_object_key = key  # type: ignore[union-attr]
        other.commit()


def test_gold_build_downloads_the_new_key_of_a_stage_retired_during_staging(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def retire(engine: Any, store: _RetiringStore, keys: dict[str, str], stage: uuid.UUID) -> None:
        new_key = keys["a"].replace("a.parquet", "a2.parquet")
        store.put_bytes(new_key, store.blobs.pop(keys["a"]))
        _set_key(engine, stage, new_key)

    result, files, store = _materialize_with_two_stages(monkeypatch, tmp_path, retire)
    assert result["silver_count"] == 2
    assert len(files) == 2
    assert store.get_calls.count(next(k for k in store.get_calls if k.endswith("a2.parquet"))) == 1


def test_gold_build_skips_a_stage_deleted_during_staging_and_adjusts_the_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def retire(engine: Any, store: _RetiringStore, keys: dict[str, str], stage: uuid.UUID) -> None:
        store.delete(keys["a"])
        _set_key(engine, stage, None)

    caplog.set_level("WARNING")
    result, files, _ = _materialize_with_two_stages(monkeypatch, tmp_path, retire)
    assert result["silver_count"] == 1
    assert result["stage_ids_count"] == 1
    assert len(files) == 1
    assert "deleted" in caplog.text


def test_gold_build_skips_a_missing_object_with_an_unchanged_key_and_warns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def retire(engine: Any, store: _RetiringStore, keys: dict[str, str], stage: uuid.UUID) -> None:
        store.delete(keys["a"])

    caplog.set_level("WARNING")
    result, files, _ = _materialize_with_two_stages(monkeypatch, tmp_path, retire)
    assert result["silver_count"] == 1
    assert len(files) == 1
    assert "unchanged" in caplog.text


def test_gold_build_still_fails_on_a_download_error_other_than_not_found(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def retire(engine: Any, store: _RetiringStore, keys: dict[str, str], stage: uuid.UUID) -> None:
        raise PermissionError("denied")

    with pytest.raises(PermissionError):
        _materialize_with_two_stages(monkeypatch, tmp_path, retire)


def _stage_id_for_key(engine: Any, silver_key: str) -> uuid.UUID:
    """Look up the id of the stage that references `silver_key`."""
    with Session(engine) as other:
        return other.execute(
            select(Stage.id).where(Stage.silver_object_key == silver_key)
        ).scalar_one()


def test_gold_build_reports_the_skipped_stages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def retire(engine: Any, store: _RetiringStore, keys: dict[str, str], stage: uuid.UUID) -> None:
        store.delete(keys["a"])

    result, _, _ = _materialize_with_two_stages(monkeypatch, tmp_path, retire)
    assert result["skipped_count"] == 1
    assert len(result["skipped_stage_ids"]) == 1


def test_gold_build_fails_and_keeps_the_previous_db_when_too_many_objects_are_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    previous = user_gold_db_path(tmp_path / "gold", GOLD_USER)
    previous.parent.mkdir(parents=True)
    _write_minimal_marts(previous, stages=1)
    before = previous.read_bytes()

    def retire(engine: Any, store: _RetiringStore, keys: dict[str, str], stage: uuid.UUID) -> None:
        for label in "abcdef":
            store.delete(keys[label])

    with pytest.raises(ValueError, match="6 of 7"):
        _materialize_with_two_stages(monkeypatch, tmp_path, retire, stage_count=7)
    assert previous.read_bytes() == before


def test_gold_build_ignores_deleted_stages_when_counting_missing_objects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def retire(engine: Any, store: _RetiringStore, keys: dict[str, str], stage: uuid.UUID) -> None:
        for label in "abcdefg":
            row_id = _stage_id_for_key(engine, keys[label])
            store.delete(keys[label])
            _set_key(engine, row_id, None)

    result, _, _ = _materialize_with_two_stages(monkeypatch, tmp_path, retire, stage_count=8)
    assert result["silver_count"] == 1
    assert result["skipped_count"] == 7


def test_gold_build_with_no_staged_stage_reports_the_counts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def retire(engine: Any, store: _RetiringStore, keys: dict[str, str], stage: uuid.UUID) -> None:
        store.delete(keys["a"])
        store.delete(keys["b"])

    with pytest.raises(ValueError, match="2 referenced, 2 skipped"):
        _materialize_with_two_stages(monkeypatch, tmp_path, retire)
