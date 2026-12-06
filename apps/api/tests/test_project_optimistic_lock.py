from __future__ import annotations

import base64
import os
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql
from sqlalchemy import delete, func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from trip_api.config import Settings
from trip_api.db import (
    AuditEvent,
    CreditLedgerEntry,
    Project,
    Stage,
    User,
    create_db_engine,
    create_session_factory,
)
from trip_api.main import create_app
from trip_api.routers import projects as projects_router
from trip_api.security import hash_password
from trip_object_store import LocalObjectStore

if TYPE_CHECKING:
    from conftest import AppHarness

_DEFAULT_TEST_POSTGRES_URL = "postgresql://trip:trip@127.0.0.1:55432/trip_test"
_API_DIR = Path(__file__).resolve().parents[1]
_DEFAULT_PW = "correct-horse-battery-staple"


def _base_postgres_url() -> str:
    return os.environ.get("TEST_POSTGRES_URL", _DEFAULT_TEST_POSTGRES_URL)


def _to_psycopg_url(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url.removeprefix("postgresql+psycopg://")
    if url.startswith("postgres://"):
        return "postgresql://" + url.removeprefix("postgres://")
    return url


def _to_sqlalchemy_url(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        return url
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url.removeprefix("postgres://")
    return url


def _replace_db_name(url: str, db_name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{db_name}", parts.query, parts.fragment))


def _make_alembic_config(sa_url: str) -> Config:
    cfg = Config(str(_API_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_API_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", sa_url)
    return cfg


@contextmanager
def _temp_postgres_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[FastAPI, Engine, sessionmaker[Session]]]:
    base_url = _base_postgres_url()
    admin_psycopg_url = _to_psycopg_url(base_url)
    temp_db_name = f"trip_api_occ_{uuid.uuid4().hex[:12]}"

    try:
        admin_conn = psycopg.connect(admin_psycopg_url, connect_timeout=3, autocommit=True)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL test database is unreachable: {exc}")

    try:
        admin_conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(temp_db_name)))
    finally:
        admin_conn.close()

    temp_sa_url = _to_sqlalchemy_url(_replace_db_name(base_url, temp_db_name))
    monkeypatch.setenv("DATABASE_URL", temp_sa_url)
    engine: Engine | None = None
    try:
        command.upgrade(_make_alembic_config(temp_sa_url), "head")
        store_dir = tmp_path / "pg_objects"
        settings = Settings(
            app_env="test",
            dev_auth_enabled=False,
            database_url=temp_sa_url,
            session_secret="postgres-test-session-secret-min-32-chars",
            token_encryption_key=base64.urlsafe_b64encode(b"p" * 32).decode("ascii"),
            local_object_store_dir=str(store_dir),
            strava_client_id="12345",
            strava_client_secret="strava-secret-xyz",
            strava_verify_token="webhook-verify-token-secret",
            rate_limit_login_max=20,
            rate_limit_render_max=20,
        )
        engine = create_db_engine(temp_sa_url)
        sf = create_session_factory(engine)
        store = LocalObjectStore(store_dir)
        app = create_app(settings, engine=engine, session_factory=sf, object_store=store)
        yield app, engine, sf
    finally:
        if engine is not None:
            engine.dispose()
        with psycopg.connect(admin_psycopg_url, connect_timeout=3, autocommit=True) as cleanup:
            cleanup.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(temp_db_name)
                )
            )


def _create_pg_user(sf: sessionmaker[Session], email: str) -> User:
    with sf() as db:
        user = User(
            email=email.lower(),
            display_name=email.split("@", 1)[0],
            password_hash=hash_password(_DEFAULT_PW),
            is_active=True,
            email_verified_at=datetime.now(UTC),
        )
        db.add(user)
        db.flush()
        db.add(
            CreditLedgerEntry(
                user_id=user.id,
                delta=10_000,
                entry_type="admin_adjustment",
                note="PG test credit seed",
            )
        )
        db.commit()
        db.refresh(user)
        return user


def _login_pg_client(app: FastAPI, email: str) -> tuple[TestClient, str]:
    client = TestClient(app)
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": _DEFAULT_PW})
    assert resp.status_code == 200, resp.text
    return client, str(resp.json()["csrf_token"])


def test_update_project_stale_revision_returns_409_and_writes_no_audit_event(
    harness: AppHarness,
) -> None:
    harness.create_user("occ-stale@example.com")
    client, csrf = harness.login_client("occ-stale@example.com")

    created = client.post(
        "/api/v1/projects",
        json={"title": "Initial Title"},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 201
    proj_id = uuid.UUID(created.json()["id"])

    updated = client.patch(
        f"/api/v1/projects/{proj_id}",
        json={"revision": 1, "title": "Updated Title"},
        headers={"X-CSRF-Token": csrf},
    )
    assert updated.status_code == 200
    assert updated.json()["revision"] == 2
    assert updated.json()["title"] == "Updated Title"

    stale = client.patch(
        f"/api/v1/projects/{proj_id}",
        json={"revision": 1, "title": "Stale Overwrite"},
        headers={"X-CSRF-Token": csrf},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"] == "Revision conflict: expected 2, got 1"

    with harness.session_factory() as db:
        project = db.scalar(select(Project).where(Project.id == proj_id))
        assert project is not None
        assert project.revision == 2
        assert project.title == "Updated Title"
        audit_events = list(
            db.scalars(
                select(AuditEvent).where(
                    AuditEvent.project_id == proj_id,
                    AuditEvent.event_type == "project.updated",
                )
            ).all()
        )
        assert len(audit_events) == 1
        assert audit_events[0].metadata_json["revision"] == 2


def test_update_project_concurrent_row_update_between_read_and_cas_returns_409(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness.create_user("occ-cas-race@example.com")
    client, csrf = harness.login_client("occ-cas-race@example.com")

    created = client.post(
        "/api/v1/projects",
        json={"title": "Original Title"},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 201
    proj_id = uuid.UUID(created.json()["id"])

    original_get_stages = projects_router.get_project_stages
    injected = False

    def _inject_concurrent_update(db: Session, project_id: uuid.UUID) -> list[Stage]:
        nonlocal injected
        stages = original_get_stages(db, project_id)
        if not injected and project_id == proj_id:
            injected = True
            with harness.session_factory() as other_db:
                other_db.execute(
                    update(Project)
                    .where(Project.id == proj_id)
                    .values(revision=2, title="Concurrent Winner")
                )
                other_db.commit()
        return stages

    monkeypatch.setattr(projects_router, "get_project_stages", _inject_concurrent_update)

    resp = client.patch(
        f"/api/v1/projects/{proj_id}",
        json={"revision": 1, "title": "Loser Title"},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "Revision conflict: expected 2, got 1"

    with harness.session_factory() as db:
        project = db.scalar(select(Project).where(Project.id == proj_id))
        assert project is not None
        assert project.revision == 2
        assert project.title == "Concurrent Winner"
        audit_count = db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.project_id == proj_id,
                AuditEvent.event_type == "project.updated",
            )
        )
        assert audit_count == 0


def test_update_project_concurrent_delete_between_read_and_cas_returns_404(
    harness: AppHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness.create_user("occ-cas-delete@example.com")
    client, csrf = harness.login_client("occ-cas-delete@example.com")

    created = client.post(
        "/api/v1/projects",
        json={"title": "Doomed Project"},
        headers={"X-CSRF-Token": csrf},
    )
    assert created.status_code == 201
    proj_id = uuid.UUID(created.json()["id"])

    original_get_stages = projects_router.get_project_stages
    injected = False

    def _inject_concurrent_delete(db: Session, project_id: uuid.UUID) -> list[Stage]:
        nonlocal injected
        stages = original_get_stages(db, project_id)
        if not injected and project_id == proj_id:
            injected = True
            with harness.session_factory() as other_db:
                other_db.execute(delete(Project).where(Project.id == proj_id))
                other_db.commit()
        return stages

    monkeypatch.setattr(projects_router, "get_project_stages", _inject_concurrent_delete)

    resp = client.patch(
        f"/api/v1/projects/{proj_id}",
        json={"revision": 1, "title": "Update After Delete"},
        headers={"X-CSRF-Token": csrf},
    )
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Project not found"

    with harness.session_factory() as db:
        audit_count = db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.event_type == "project.updated")
        )
        assert audit_count == 0


@pytest.mark.postgres
def test_postgres_concurrent_project_patch_cas_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _temp_postgres_app(tmp_path, monkeypatch) as (app, _engine, sf):
        _create_pg_user(sf, "occ-pg-race@example.com")
        client, csrf = _login_pg_client(app, "occ-pg-race@example.com")
        cookies = dict(client.cookies)

        created = client.post(
            "/api/v1/projects",
            json={"title": "Barrier Race Project"},
            headers={"X-CSRF-Token": csrf},
        )
        assert created.status_code == 201
        proj_id = uuid.UUID(created.json()["id"])

        workers = 6
        barrier = Barrier(workers)

        def _patch_project(idx: int) -> tuple[int, dict[str, Any]]:
            thread_client = TestClient(app, cookies=cookies)
            barrier.wait(timeout=10.0)
            resp = thread_client.patch(
                f"/api/v1/projects/{proj_id}",
                json={"revision": 1, "title": f"Concurrent Title {idx}"},
                headers={"X-CSRF-Token": csrf},
            )
            return int(resp.status_code), resp.json()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_patch_project, range(workers)))

        winners = [payload for status, payload in results if status == 200]
        conflicts = [payload for status, payload in results if status == 409]
        assert len(winners) == 1, results
        assert len(conflicts) == workers - 1, results
        assert winners[0]["revision"] == 2
        for conflict in conflicts:
            assert conflict["detail"] == "Revision conflict: expected 2, got 1"

        with sf() as db:
            project = db.scalar(select(Project).where(Project.id == proj_id))
            assert project is not None
            assert project.revision == 2
            assert project.title == winners[0]["title"]
            audit_events = list(
                db.scalars(
                    select(AuditEvent).where(
                        AuditEvent.project_id == proj_id,
                        AuditEvent.event_type == "project.updated",
                    )
                ).all()
            )
            assert len(audit_events) == 1
            assert audit_events[0].metadata_json["revision"] == 2
