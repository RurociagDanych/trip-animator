from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import boto3
import pytest
from alembic import command
from alembic.config import Config
from botocore.exceptions import ClientError
from sqlalchemy import select
from trip_api.cli import main as cli_main
from trip_api.config import Settings
from trip_api.db import (
    EmailVerificationToken,
    OAuthState,
    PasswordResetToken,
    Project,
    RateLimitRecord,
    RenderJob,
    RenderJobChunk,
    SessionRecord,
    User,
    create_db_engine,
    create_session_factory,
)
from trip_api.reaper import build_object_store, reap_expired
from trip_object_store import LocalObjectStore, S3ObjectStore

if TYPE_CHECKING:
    from conftest import AppHarness


def _seed_project(harness: AppHarness, email: str) -> tuple[User, Project]:
    user = harness.create_user(email)
    with harness.session_factory() as db:
        proj = Project(
            owner_user_id=user.id,
            title="Reaper Test Project",
            revision=1,
            settings_json={},
        )
        db.add(proj)
        db.commit()
        db.refresh(proj)
        return user, proj


def test_reap_expired_prunes_only_expired_records_and_blobs(harness: AppHarness) -> None:
    user, proj = _seed_project(harness, "reaper@example.com")
    now = datetime.now(UTC)

    expired_sess_id = uuid.uuid4()
    active_sess_id = uuid.uuid4()

    harness.store.put_bytes("outputs/exp1.mp4", b"mp4-exp1")
    harness.store.put_bytes("outputs/exp1.webp", b"webp-exp1")
    harness.store.put_bytes("outputs/exp2.mp4", b"mp4-exp2")
    harness.store.put_bytes("outputs/fresh.mp4", b"mp4-fresh")
    harness.store.put_bytes("outputs/fresh.webp", b"webp-fresh")

    with harness.session_factory() as db:
        db.add_all(
            [
                SessionRecord(
                    id=expired_sess_id,
                    user_id=user.id,
                    token_hash="h" * 64,
                    csrf_token="c1",
                    expires_at=now - timedelta(minutes=5),
                ),
                SessionRecord(
                    id=active_sess_id,
                    user_id=user.id,
                    token_hash="a" * 64,
                    csrf_token="c2",
                    expires_at=now + timedelta(hours=12),
                ),
                OAuthState(
                    user_id=user.id,
                    session_id=active_sess_id,
                    provider="strava",
                    state_hash="s1" * 32,
                    code_verifier_enc="v1:enc",
                    expires_at=now - timedelta(minutes=1),
                ),
                OAuthState(
                    user_id=user.id,
                    session_id=expired_sess_id,
                    provider="strava",
                    state_hash="s2" * 32,
                    code_verifier_enc="v1:enc",
                    expires_at=now + timedelta(minutes=5),
                ),
                OAuthState(
                    user_id=user.id,
                    session_id=active_sess_id,
                    provider="strava",
                    state_hash="s3" * 32,
                    code_verifier_enc="v1:enc",
                    expires_at=now + timedelta(minutes=10),
                ),
                EmailVerificationToken(
                    user_id=user.id,
                    token_hash="e1" * 32,
                    expires_at=now - timedelta(minutes=5),
                ),
                EmailVerificationToken(
                    user_id=user.id,
                    token_hash="e2" * 32,
                    expires_at=now + timedelta(hours=12),
                    used_at=now - timedelta(minutes=2),
                ),
                EmailVerificationToken(
                    user_id=user.id,
                    token_hash="e3" * 32,
                    expires_at=now + timedelta(hours=12),
                ),
                PasswordResetToken(
                    user_id=user.id,
                    token_hash="p1" * 32,
                    expires_at=now - timedelta(minutes=5),
                ),
                PasswordResetToken(
                    user_id=user.id,
                    token_hash="p2" * 32,
                    expires_at=now + timedelta(minutes=30),
                    used_at=now - timedelta(minutes=1),
                ),
                PasswordResetToken(
                    user_id=user.id,
                    token_hash="p3" * 32,
                    expires_at=now + timedelta(minutes=30),
                ),
                RateLimitRecord(
                    bucket_key="login:stale",
                    window_start=now - timedelta(hours=48),
                    request_count=3,
                    updated_at=now - timedelta(hours=48),
                ),
                RateLimitRecord(
                    bucket_key="login:fresh",
                    window_start=now - timedelta(minutes=5),
                    request_count=1,
                    updated_at=now - timedelta(minutes=5),
                ),
                RenderJob(
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="exp-ttl-1",
                    idempotency_hash="x" * 64,
                    spec_json={},
                    status="succeeded",
                    progress_pct=100,
                    attempt_count=1,
                    output_object_key="outputs/exp1.mp4",
                    thumbnail_key="outputs/exp1.webp",
                    expires_at=now - timedelta(hours=1),
                    created_at=now - timedelta(hours=2),
                    updated_at=now - timedelta(hours=2),
                ),
                RenderJob(
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="exp-ret-2",
                    idempotency_hash="y" * 64,
                    spec_json={},
                    status="failed",
                    progress_pct=40,
                    attempt_count=3,
                    output_object_key="outputs/exp2.mp4",
                    thumbnail_key=None,
                    expires_at=None,
                    created_at=now - timedelta(days=10),
                    updated_at=now - timedelta(days=10),
                ),
                RenderJob(
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="active-queued-3",
                    idempotency_hash="z" * 64,
                    spec_json={},
                    status="queued",
                    progress_pct=0,
                    attempt_count=0,
                    expires_at=None,
                    created_at=now - timedelta(days=20),
                    updated_at=now - timedelta(days=20),
                ),
                RenderJob(
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="fresh-ok-4",
                    idempotency_hash="w" * 64,
                    spec_json={},
                    status="succeeded",
                    progress_pct=100,
                    attempt_count=1,
                    output_object_key="outputs/fresh.mp4",
                    thumbnail_key="outputs/fresh.webp",
                    expires_at=now + timedelta(days=5),
                    created_at=now - timedelta(days=1),
                    updated_at=now - timedelta(days=1),
                ),
            ]
        )
        db.commit()

        dry = reap_expired(
            db,
            harness.store,
            now=now,
            render_retention_days=7,
            rate_limit_retention_hours=24,
            dry_run=True,
        )
        assert dry.dry_run is True
        assert dry.sessions_deleted == 1
        assert dry.oauth_states_deleted == 2
        assert dry.verification_tokens_deleted == 2
        assert dry.password_reset_tokens_deleted == 2
        assert dry.rate_limits_deleted == 1
        assert dry.render_jobs_deleted == 2
        assert dry.blobs_deleted == 3
        assert harness.store.get_bytes("outputs/exp1.mp4") == b"mp4-exp1"

        res = reap_expired(
            db,
            harness.store,
            now=now,
            render_retention_days=7,
            rate_limit_retention_hours=24,
            dry_run=False,
        )
        assert res.dry_run is False
        assert res.sessions_deleted == 1
        assert res.oauth_states_deleted == 2
        assert res.verification_tokens_deleted == 2
        assert res.password_reset_tokens_deleted == 2
        assert res.rate_limits_deleted == 1
        assert res.render_jobs_deleted == 2
        assert res.blobs_deleted == 3

        remaining_sessions = db.scalars(select(SessionRecord)).all()
        assert [s.id for s in remaining_sessions] == [active_sess_id]

        remaining_states = db.scalars(select(OAuthState)).all()
        assert len(remaining_states) == 1
        assert remaining_states[0].state_hash == "s3" * 32

        remaining_verifications = db.scalars(select(EmailVerificationToken)).all()
        assert [v.token_hash for v in remaining_verifications] == ["e3" * 32]

        remaining_resets = db.scalars(select(PasswordResetToken)).all()
        assert [r.token_hash for r in remaining_resets] == ["p3" * 32]

        remaining_limits = db.scalars(select(RateLimitRecord)).all()
        assert [r.bucket_key for r in remaining_limits] == ["login:fresh"]

        remaining_jobs = db.scalars(select(RenderJob)).all()
        assert {j.idempotency_key for j in remaining_jobs} == {
            "active-queued-3",
            "fresh-ok-4",
        }

    with pytest.raises(FileNotFoundError):
        harness.store.resolve_existing_path("outputs/exp1.mp4")
    with pytest.raises(FileNotFoundError):
        harness.store.resolve_existing_path("outputs/exp1.webp")
    with pytest.raises(FileNotFoundError):
        harness.store.resolve_existing_path("outputs/exp2.mp4")
    assert harness.store.get_bytes("outputs/fresh.mp4") == b"mp4-fresh"
    assert harness.store.get_bytes("outputs/fresh.webp") == b"webp-fresh"


def test_reap_keeps_render_job_if_blob_delete_fails(harness: AppHarness) -> None:
    class FailingStore(LocalObjectStore):
        def delete(self, key: str) -> None:
            raise RuntimeError("S3 outage")

    user, proj = _seed_project(harness, "failstore@example.com")
    now = datetime.now(UTC)
    harness.store.put_bytes("outputs/keepme.mp4", b"video-data")
    harness.store.put_bytes("outputs/keepme.webp", b"thumb-data")

    with harness.session_factory() as db:
        db.add(
            RenderJob(
                project_id=proj.id,
                owner_user_id=user.id,
                idempotency_key="fail-delete-1",
                idempotency_hash="f" * 64,
                spec_json={},
                status="succeeded",
                progress_pct=100,
                attempt_count=1,
                output_object_key="outputs/keepme.mp4",
                thumbnail_key="outputs/keepme.webp",
                expires_at=now - timedelta(days=1),
                created_at=now - timedelta(days=2),
                updated_at=now - timedelta(days=2),
            )
        )
        db.commit()

        failing_store = FailingStore(harness.store.root_dir)
        report = reap_expired(db, failing_store, now=now)
        assert report.render_jobs_deleted == 0
        assert report.blobs_deleted == 0
        assert len(db.scalars(select(RenderJob)).all()) == 1


def test_reap_orphan_jobs_missing_blobs_s3_and_validation(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, proj = _seed_project(harness, "orphan@example.com")
    now = datetime.now(UTC)

    with harness.session_factory() as db:
        with pytest.raises(ValueError, match="render_retention_days"):
            reap_expired(db, harness.store, render_retention_days=0)
        with pytest.raises(ValueError, match="rate_limit_retention_hours"):
            reap_expired(db, harness.store, rate_limit_retention_hours=0)

    with harness.session_factory() as db:
        db.add_all(
            [
                RenderJob(
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="orphan-missing-local",
                    idempotency_hash="a" * 64,
                    spec_json={},
                    status="succeeded",
                    progress_pct=100,
                    attempt_count=1,
                    output_object_key="outputs/already-gone.mp4",
                    thumbnail_key="outputs/already-gone.webp",
                    expires_at=now - timedelta(minutes=1),
                    created_at=now - timedelta(hours=1),
                    updated_at=now - timedelta(hours=1),
                ),
                RenderJob(
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="cancelled-old",
                    idempotency_hash="b" * 64,
                    spec_json={},
                    status="cancelled",
                    progress_pct=10,
                    attempt_count=1,
                    output_object_key=None,
                    thumbnail_key=None,
                    expires_at=None,
                    created_at=now - timedelta(days=9),
                    updated_at=now - timedelta(days=9),
                ),
                RenderJob(
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="running-preserved",
                    idempotency_hash="c" * 64,
                    spec_json={},
                    status="running",
                    progress_pct=50,
                    attempt_count=1,
                    output_object_key=None,
                    thumbnail_key=None,
                    expires_at=now - timedelta(days=1),
                    created_at=now - timedelta(days=20),
                    updated_at=now - timedelta(days=20),
                ),
            ]
        )
        db.commit()

        naive_now = now.replace(tzinfo=None)
        res = reap_expired(db, harness.store, now=naive_now, render_retention_days=7)
        assert res.render_jobs_deleted == 2
        assert res.blobs_deleted == 0
        remaining = db.scalars(select(RenderJob)).all()
        assert [r.idempotency_key for r in remaining] == ["running-preserved"]

    class MissingOnDeleteStore(LocalObjectStore):
        def delete(self, key: str) -> None:
            raise FileNotFoundError(key)

    from trip_api.reaper import _delete_blob_safe

    ok, deleted = _delete_blob_safe(MissingOnDeleteStore(harness.store.root_dir), "outputs/x.mp4")
    assert ok is True
    assert deleted is False

    deleted_s3_keys: list[str] = []

    class FakeS3Client:
        def head_object(self, **kwargs: Any) -> dict[str, Any]:
            if str(kwargs["Key"]) == "outputs/missing-s3.mp4":
                raise ClientError(
                    {"Error": {"Code": "404"}, "ResponseMetadata": {"HTTPStatusCode": 404}},
                    "HeadObject",
                )
            return {"ContentLength": 4}

        def delete_object(self, **kwargs: Any) -> None:
            deleted_s3_keys.append(str(kwargs["Key"]))

    monkeypatch.setattr(boto3, "client", lambda *_args, **_kwargs: FakeS3Client())
    s3_cfg = Settings(
        app_env="test",
        object_store_backend="s3",
        s3_endpoint_url="http://localhost:9000",
        s3_access_key_id="k",
        s3_secret_access_key="s",
        s3_bucket="trip-test",
        s3_region="us-east-1",
    )
    built_store = build_object_store(s3_cfg)
    assert isinstance(built_store, S3ObjectStore)

    with harness.session_factory() as db:
        db.add(
            RenderJob(
                project_id=proj.id,
                owner_user_id=user.id,
                idempotency_key="s3-cleanup-job",
                idempotency_hash="d" * 64,
                spec_json={},
                status="failed",
                progress_pct=0,
                attempt_count=2,
                output_object_key="outputs/missing-s3.mp4",
                thumbnail_key="outputs/present-s3.webp",
                expires_at=now - timedelta(minutes=1),
                created_at=now - timedelta(days=1),
                updated_at=now - timedelta(days=1),
            )
        )
        db.commit()
        s3_res = reap_expired(db, built_store, now=now)
        assert s3_res.render_jobs_deleted == 1
        assert s3_res.blobs_deleted == 1
        assert deleted_s3_keys == ["outputs/present-s3.webp"]


def test_cli_reap_dry_run_and_execute(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "reap_cli.db"
    db_url = f"sqlite:///{db_file}"
    store_dir = tmp_path / "objects"

    api_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(api_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(api_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    monkeypatch.setenv("OBJECT_STORE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_OBJECT_STORE_DIR", str(store_dir))
    monkeypatch.setenv("DATABASE_URL", db_url)

    store = LocalObjectStore(store_dir)
    store.put_bytes("outputs/cli-exp.mp4", b"video-bytes")

    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    now = datetime.now(UTC)
    try:
        with sf() as db:
            user = User(
                email="cli-reap@example.com",
                display_name="CLI Reap",
                password_hash="argon2-placeholder",
                is_active=True,
            )
            db.add(user)
            db.flush()
            proj = Project(
                owner_user_id=user.id,
                title="CLI Project",
                revision=1,
                settings_json={},
            )
            db.add(proj)
            db.flush()
            db.add(
                SessionRecord(
                    user_id=user.id,
                    token_hash="t" * 64,
                    csrf_token="csrf",
                    expires_at=now - timedelta(hours=2),
                )
            )
            db.add(
                EmailVerificationToken(
                    user_id=user.id,
                    token_hash="v" * 64,
                    expires_at=now - timedelta(hours=1),
                )
            )
            db.add(
                PasswordResetToken(
                    user_id=user.id,
                    token_hash="r" * 64,
                    expires_at=now - timedelta(minutes=15),
                )
            )
            db.add(
                RenderJob(
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="cli-job-1",
                    idempotency_hash="k" * 64,
                    spec_json={},
                    status="succeeded",
                    progress_pct=100,
                    attempt_count=1,
                    output_object_key="outputs/cli-exp.mp4",
                    thumbnail_key=None,
                    expires_at=now - timedelta(minutes=10),
                    created_at=now - timedelta(days=1),
                    updated_at=now - timedelta(days=1),
                )
            )
            db.commit()
    finally:
        engine.dispose()

    assert cli_main(["reap", "--render-retention-days", "0", "--database-url", db_url]) == 1
    assert "render_retention_days" in capsys.readouterr().err

    rc_text = cli_main(["reap", "--dry-run", "--database-url", db_url])
    assert rc_text == 0
    text_out = capsys.readouterr().out
    assert "Reap complete (dry_run=True):" in text_out
    assert "render_jobs=1" in text_out
    assert "password_reset_tokens=1" in text_out

    rc_dry = cli_main(["reap", "--dry-run", "--json", "--database-url", db_url])
    assert rc_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["dry_run"] is True
    assert dry_out["sessions_deleted"] == 1
    assert dry_out["verification_tokens_deleted"] == 1
    assert dry_out["password_reset_tokens_deleted"] == 1
    assert dry_out["render_jobs_deleted"] == 1
    assert dry_out["blobs_deleted"] == 1
    assert store.get_bytes("outputs/cli-exp.mp4") == b"video-bytes"

    rc_exec = cli_main(["reap", "--json", "--database-url", db_url])
    assert rc_exec == 0
    exec_out = json.loads(capsys.readouterr().out)
    assert exec_out["dry_run"] is False
    assert exec_out["sessions_deleted"] == 1
    assert exec_out["verification_tokens_deleted"] == 1
    assert exec_out["password_reset_tokens_deleted"] == 1
    assert exec_out["render_jobs_deleted"] == 1
    assert exec_out["blobs_deleted"] == 1
    with pytest.raises(FileNotFoundError):
        store.resolve_existing_path("outputs/cli-exp.mp4")


def test_reap_expired_deletes_chunk_manifest_blob(harness: AppHarness) -> None:
    user, proj = _seed_project(harness, "chunk-reap@example.com")
    now = datetime.now(UTC)
    exp_job_id = uuid.uuid4()
    manifest_key = f"outputs/manifests/{exp_job_id}.json"
    harness.store.put_bytes(manifest_key, b'{"job_id":"exp"}', content_type="application/json")

    with harness.session_factory() as db:
        db.add(
            RenderJob(
                id=exp_job_id,
                project_id=proj.id,
                owner_user_id=user.id,
                idempotency_key="exp-chunk-manifest",
                idempotency_hash="m" * 64,
                spec_json={},
                status="failed",
                progress_pct=50,
                attempt_count=3,
                is_chunked=True,
                output_object_key=None,
                thumbnail_key=None,
                expires_at=now - timedelta(hours=1),
                created_at=now - timedelta(days=2),
                updated_at=now - timedelta(days=2),
            )
        )
        db.commit()

        rep = reap_expired(db, harness.store, now=now, dry_run=False)
        assert rep.render_jobs_deleted == 1
        assert rep.blobs_deleted == 1

    with pytest.raises(FileNotFoundError):
        harness.store.resolve_existing_path(manifest_key)


def test_reap_expired_releases_db_transaction_before_blob_io(harness: AppHarness) -> None:
    user, proj = _seed_project(harness, "tx-boundary@example.com")
    now = datetime.now(UTC)

    job_ids = [uuid.uuid4() for _ in range(3)]
    for idx in range(len(job_ids)):
        harness.store.put_bytes(f"outputs/tx-{idx}.mp4", f"mp4-{idx}".encode())
        harness.store.put_bytes(f"outputs/tx-{idx}.webp", f"webp-{idx}".encode())
    manifest_key = f"outputs/manifests/{job_ids[0]}.json"
    chunk_key = f"outputs/chunks/{job_ids[0]}/0.mp4"
    harness.store.put_bytes(manifest_key, b'{"chunked":true}', content_type="application/json")
    harness.store.put_bytes(chunk_key, b"chunk-0")

    with harness.session_factory() as db:
        db.add(
            SessionRecord(
                user_id=user.id,
                token_hash="z" * 64,
                csrf_token="csrf-tx",
                expires_at=now - timedelta(minutes=10),
            )
        )
        for idx, job_id in enumerate(job_ids):
            db.add(
                RenderJob(
                    id=job_id,
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key=f"tx-job-{idx}",
                    idempotency_hash=f"{idx}" * 64,
                    spec_json={},
                    status="succeeded",
                    progress_pct=100,
                    attempt_count=1,
                    is_chunked=(idx == 0),
                    output_object_key=f"outputs/tx-{idx}.mp4",
                    thumbnail_key=f"outputs/tx-{idx}.webp",
                    expires_at=now - timedelta(hours=1),
                    created_at=now - timedelta(days=2),
                    updated_at=now - timedelta(days=2),
                )
            )
        db.flush()
        db.add(
            RenderJobChunk(
                render_job_id=job_ids[0],
                chunk_index=0,
                start_frame=0,
                end_frame=60,
                status="succeeded",
                chunk_object_key=chunk_key,
            )
        )
        db.commit()

        exists_calls: list[str] = []
        delete_calls: list[str] = []
        sessions_remaining_at_first_io: list[int] = []

        class TxSpyStore(LocalObjectStore):
            def exists(self, key: str) -> bool:
                assert not db.in_transaction()
                if not exists_calls:
                    with harness.session_factory() as check_db:
                        sessions_remaining_at_first_io.append(
                            len(check_db.scalars(select(SessionRecord)).all())
                        )
                exists_calls.append(key)
                return super().exists(key)

            def delete(self, key: str) -> None:
                assert not db.in_transaction()
                delete_calls.append(key)
                super().delete(key)

        spy_store = TxSpyStore(harness.store.root_dir)
        report = reap_expired(db, spy_store, now=now, render_delete_batch_size=2)

        assert not db.in_transaction()
        assert sessions_remaining_at_first_io == [0]
        assert report.sessions_deleted == 1
        assert report.render_jobs_deleted == 3
        assert report.blobs_deleted == 8
        assert len(exists_calls) == 8
        assert len(delete_calls) == 8
        assert db.scalars(select(RenderJob)).all() == []
        assert db.scalars(select(RenderJobChunk)).all() == []


def test_reap_expired_batches_render_deletes_and_clamps_batch_size(
    harness: AppHarness,
) -> None:
    user, proj = _seed_project(harness, "batch-reap@example.com")
    now = datetime.now(UTC)

    with harness.session_factory() as db:
        for idx in range(5):
            job_id = uuid.uuid4()
            output_key = f"outputs/batch-{idx}.mp4"
            harness.store.put_bytes(output_key, f"batch-{idx}".encode())
            db.add(
                RenderJob(
                    id=job_id,
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key=f"batch-job-{idx}",
                    idempotency_hash=f"b{idx:063d}",
                    spec_json={},
                    status="succeeded",
                    progress_pct=100,
                    attempt_count=1,
                    output_object_key=output_key,
                    thumbnail_key=None,
                    expires_at=now - timedelta(hours=1),
                    created_at=now - timedelta(days=2),
                    updated_at=now - timedelta(days=2),
                )
            )
            if idx == 0:
                db.flush()
                chunk_key = f"outputs/chunks/{job_id}/0.mp4"
                harness.store.put_bytes(chunk_key, b"batch-chunk-0")
                db.add(
                    RenderJobChunk(
                        render_job_id=job_id,
                        chunk_index=0,
                        start_frame=0,
                        end_frame=30,
                        status="succeeded",
                        chunk_object_key=chunk_key,
                    )
                )
        db.commit()

        commit_count = 0
        original_commit = db.commit

        def counting_commit() -> None:
            nonlocal commit_count
            commit_count += 1
            original_commit()

        db.commit = counting_commit  # type: ignore[method-assign]
        try:
            report = reap_expired(db, harness.store, now=now, render_delete_batch_size=2)
        finally:
            db.commit = original_commit  # type: ignore[method-assign]

        assert commit_count == 4
        assert report.render_jobs_deleted == 5
        assert report.blobs_deleted == 6
        assert db.scalars(select(RenderJob)).all() == []
        assert db.scalars(select(RenderJobChunk)).all() == []

        for idx in range(2):
            output_key = f"outputs/clamp-{idx}.mp4"
            harness.store.put_bytes(output_key, f"clamp-{idx}".encode())
            db.add(
                RenderJob(
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key=f"clamp-job-{idx}",
                    idempotency_hash=f"c{idx:063d}",
                    spec_json={},
                    status="failed",
                    progress_pct=10,
                    attempt_count=1,
                    output_object_key=output_key,
                    thumbnail_key=None,
                    expires_at=now - timedelta(hours=1),
                    created_at=now - timedelta(days=2),
                    updated_at=now - timedelta(days=2),
                )
            )
        db.commit()

        clamp_report = reap_expired(db, harness.store, now=now, render_delete_batch_size=0)
        assert clamp_report.render_jobs_deleted == 2
        assert clamp_report.blobs_deleted == 2
        assert db.scalars(select(RenderJob)).all() == []


def test_reap_expired_partial_s3_failure_retries_on_next_pass(harness: AppHarness) -> None:
    user, proj = _seed_project(harness, "partial-retry@example.com")
    now = datetime.now(UTC)

    job_a_id = uuid.uuid4()
    job_b_id = uuid.uuid4()
    job_c_id = uuid.uuid4()
    failing_chunk_key = f"outputs/chunks/{job_b_id}/0.mp4"

    harness.store.put_bytes("outputs/partial-a.mp4", b"a")
    harness.store.put_bytes("outputs/partial-b.mp4", b"b")
    harness.store.put_bytes(failing_chunk_key, b"b-chunk")
    harness.store.put_bytes("outputs/partial-c.mp4", b"c")

    with harness.session_factory() as db:
        db.add(
            SessionRecord(
                user_id=user.id,
                token_hash="q" * 64,
                csrf_token="csrf-partial",
                expires_at=now - timedelta(minutes=5),
            )
        )
        db.add_all(
            [
                RenderJob(
                    id=job_a_id,
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="partial-a",
                    idempotency_hash="1" * 64,
                    spec_json={},
                    status="succeeded",
                    progress_pct=100,
                    attempt_count=1,
                    output_object_key="outputs/partial-a.mp4",
                    thumbnail_key=None,
                    expires_at=now - timedelta(hours=1),
                    created_at=now - timedelta(days=2),
                    updated_at=now - timedelta(days=2),
                ),
                RenderJob(
                    id=job_b_id,
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="partial-b",
                    idempotency_hash="2" * 64,
                    spec_json={},
                    status="succeeded",
                    progress_pct=100,
                    attempt_count=1,
                    output_object_key="outputs/partial-b.mp4",
                    thumbnail_key=None,
                    expires_at=now - timedelta(hours=1),
                    created_at=now - timedelta(days=2),
                    updated_at=now - timedelta(days=2),
                ),
                RenderJob(
                    id=job_c_id,
                    project_id=proj.id,
                    owner_user_id=user.id,
                    idempotency_key="partial-c",
                    idempotency_hash="3" * 64,
                    spec_json={},
                    status="cancelled",
                    progress_pct=20,
                    attempt_count=1,
                    output_object_key="outputs/partial-c.mp4",
                    thumbnail_key=None,
                    expires_at=now - timedelta(hours=1),
                    created_at=now - timedelta(days=2),
                    updated_at=now - timedelta(days=2),
                ),
            ]
        )
        db.flush()
        db.add(
            RenderJobChunk(
                render_job_id=job_b_id,
                chunk_index=0,
                start_frame=0,
                end_frame=60,
                status="succeeded",
                chunk_object_key=failing_chunk_key,
            )
        )
        db.commit()

        class PartialFailStore(LocalObjectStore):
            def delete(self, key: str) -> None:
                if key == failing_chunk_key:
                    raise RuntimeError("transient S3 error")
                super().delete(key)

        first_pass = reap_expired(
            db,
            PartialFailStore(harness.store.root_dir),
            now=now,
            render_delete_batch_size=2,
        )
        assert first_pass.sessions_deleted == 1
        assert first_pass.render_jobs_deleted == 2
        assert first_pass.blobs_deleted == 3
        remaining_jobs = db.scalars(select(RenderJob)).all()
        assert [j.id for j in remaining_jobs] == [job_b_id]
        remaining_chunks = db.scalars(select(RenderJobChunk)).all()
        assert [c.render_job_id for c in remaining_chunks] == [job_b_id]
        assert harness.store.exists(failing_chunk_key)

        second_pass = reap_expired(
            db,
            harness.store,
            now=now,
            render_delete_batch_size=2,
        )
        assert second_pass.sessions_deleted == 0
        assert second_pass.render_jobs_deleted == 1
        assert second_pass.blobs_deleted == 1
        assert db.scalars(select(RenderJob)).all() == []
        assert db.scalars(select(RenderJobChunk)).all() == []
        assert not harness.store.exists(failing_chunk_key)


def _seed_expired_job_with_chunk(
    harness: AppHarness, email: str, now: datetime
) -> tuple[uuid.UUID, str]:
    user, proj = _seed_project(harness, email)
    job_id = uuid.uuid4()
    chunk_key = f"outputs/chunks/{job_id}/0.mp4"
    harness.store.put_bytes(chunk_key, b"chunk-0")
    with harness.session_factory() as db:
        db.add(
            RenderJob(
                id=job_id,
                project_id=proj.id,
                owner_user_id=user.id,
                idempotency_key=f"scope-{job_id}",
                idempotency_hash="s" * 64,
                spec_json={},
                status="succeeded",
                progress_pct=100,
                attempt_count=1,
                is_chunked=False,
                expires_at=now - timedelta(hours=1),
                created_at=now - timedelta(days=2),
                updated_at=now - timedelta(days=2),
            )
        )
        db.flush()
        db.add(
            RenderJobChunk(
                render_job_id=job_id,
                chunk_index=0,
                start_frame=0,
                end_frame=60,
                status="succeeded",
                chunk_object_key=chunk_key,
            )
        )
        db.commit()
    return job_id, chunk_key


def test_reap_keeps_chunks_when_job_status_flips_after_snapshot(harness: AppHarness) -> None:
    now = datetime.now(UTC)
    job_id, chunk_key = _seed_expired_job_with_chunk(harness, "flip@example.com", now)

    class FlippingStore(LocalObjectStore):
        def delete(self, key: str) -> None:
            super().delete(key)
            with harness.session_factory() as other:
                job = other.get(RenderJob, job_id)
                assert job is not None
                job.status = "queued"
                other.commit()

    with harness.session_factory() as db:
        report = reap_expired(db, FlippingStore(harness.store.root_dir), now=now)

    assert report.render_jobs_deleted == 0
    with harness.session_factory() as db:
        assert db.get(RenderJob, job_id) is not None
        assert len(db.scalars(select(RenderJobChunk)).all()) == 1


def test_reap_leaves_chunks_added_after_snapshot(harness: AppHarness) -> None:
    now = datetime.now(UTC)
    job_id, _ = _seed_expired_job_with_chunk(harness, "late-chunk@example.com", now)

    class LateChunkStore(LocalObjectStore):
        def delete(self, key: str) -> None:
            super().delete(key)
            with harness.session_factory() as other:
                other.add(
                    RenderJobChunk(
                        render_job_id=job_id,
                        chunk_index=1,
                        start_frame=60,
                        end_frame=120,
                        status="succeeded",
                        chunk_object_key=f"outputs/chunks/{job_id}/1.mp4",
                    )
                )
                other.commit()

    with harness.session_factory() as db:
        report = reap_expired(db, LateChunkStore(harness.store.root_dir), now=now)

    assert report.render_jobs_deleted == 0
    with harness.session_factory() as db:
        assert db.get(RenderJob, job_id) is not None
        remaining = db.scalars(select(RenderJobChunk)).all()
        assert [c.chunk_index for c in remaining] == [1]


def test_reap_expired_caps_render_jobs_per_pass(
    harness: AppHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("trip_api.reaper._MAX_RENDER_JOBS_PER_PASS", 2)
    now = datetime.now(UTC)
    for idx in range(3):
        _seed_expired_job_with_chunk(harness, f"cap{idx}@example.com", now)

    with harness.session_factory() as db:
        first = reap_expired(db, harness.store, now=now)
        second = reap_expired(db, harness.store, now=now)

    assert first.render_jobs_deleted == 2
    assert second.render_jobs_deleted == 1
