from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
import trip_api.rate_limit as rate_limit_module
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from psycopg import sql
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from trip_api.db import (
    RateLimitRecord,
    User,
    create_db_engine,
    create_session_factory,
)
from trip_api.rate_limit import check_rate_limit

if TYPE_CHECKING:
    from conftest import HarnessFactory

_DEFAULT_TEST_POSTGRES_URL = "postgresql://trip:trip@127.0.0.1:55432/trip_test"
_API_DIR = Path(__file__).resolve().parents[1]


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


@pytest.fixture
def pg_temp_db_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    base_url = _base_postgres_url()
    admin_psycopg_url = _to_psycopg_url(base_url)
    temp_db_name = f"trip_rl_iso_{uuid.uuid4().hex[:12]}"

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
    try:
        yield temp_sa_url
    finally:
        with psycopg.connect(admin_psycopg_url, connect_timeout=3, autocommit=True) as cleanup:
            cleanup.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(temp_db_name)
                )
            )


def test_rate_limit_allow_preserves_caller_uncommitted_state(
    make_harness: HarnessFactory,
) -> None:
    h = make_harness()

    with h.session_factory() as db:
        pending_user = User(
            email="pending-allow@example.com",
            display_name="Pending Allow",
            password_hash=None,
            is_active=True,
        )
        db.add(pending_user)

        check_rate_limit(db, bucket_key="iso-allow", limit=3, window_seconds=60, cost=1)
        check_rate_limit(db, bucket_key="iso-allow", limit=3, window_seconds=60, cost=1)

        assert pending_user in db.new

        with h.session_factory() as verify_db:
            assert (
                verify_db.scalar(select(User).where(User.email == "pending-allow@example.com"))
                is None
            )
            rl_row = verify_db.scalar(
                select(RateLimitRecord).where(RateLimitRecord.bucket_key == "iso-allow")
            )
            assert rl_row is not None
            assert rl_row.request_count == 2

        db.commit()

    with h.session_factory() as verify_db:
        committed_user = verify_db.scalar(
            select(User).where(User.email == "pending-allow@example.com")
        )
        assert committed_user is not None


def test_rate_limit_insert_race_preserves_caller_uncommitted_state(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = make_harness()
    orig_open_session = rate_limit_module._open_rate_limit_session
    race_state = {"triggered": False}

    def _racing_open_session(caller_db: Any) -> Any:
        rl_db = orig_open_session(caller_db)
        orig_commit = rl_db.commit

        def _racing_commit() -> None:
            if not race_state["triggered"]:
                race_state["triggered"] = True
                with h.session_factory() as other_db:
                    now = datetime.now(UTC)
                    other_db.add(
                        RateLimitRecord(
                            bucket_key="iso-race",
                            window_start=now,
                            request_count=1,
                            updated_at=now,
                        )
                    )
                    other_db.commit()
                raise IntegrityError("insert race", {}, Exception("unique"))
            orig_commit()

        monkeypatch.setattr(rl_db, "commit", _racing_commit)
        return rl_db

    monkeypatch.setattr(rate_limit_module, "_open_rate_limit_session", _racing_open_session)

    with h.session_factory() as db:
        pending_user = User(
            email="pending-race@example.com",
            display_name="Pending Race",
            password_hash=None,
            is_active=True,
        )
        db.add(pending_user)

        check_rate_limit(db, bucket_key="iso-race", limit=3, window_seconds=60, cost=1)

        assert race_state["triggered"] is True
        assert pending_user in db.new

        with h.session_factory() as verify_db:
            assert (
                verify_db.scalar(select(User).where(User.email == "pending-race@example.com"))
                is None
            )
            rl_row = verify_db.scalar(
                select(RateLimitRecord).where(RateLimitRecord.bucket_key == "iso-race")
            )
            assert rl_row is not None
            assert rl_row.request_count == 2

        db.rollback()

    with h.session_factory() as verify_db:
        assert (
            verify_db.scalar(select(User).where(User.email == "pending-race@example.com")) is None
        )
        rl_row = verify_db.scalar(
            select(RateLimitRecord).where(RateLimitRecord.bucket_key == "iso-race")
        )
        assert rl_row is not None
        assert rl_row.request_count == 2


def test_rate_limit_429_preserves_caller_uncommitted_state(
    make_harness: HarnessFactory,
) -> None:
    h = make_harness()

    with h.session_factory() as seed_db:
        past = datetime.now(UTC) - timedelta(seconds=120)
        seed_db.add(
            RateLimitRecord(
                bucket_key="iso-429-expired",
                window_start=past,
                request_count=1,
                updated_at=past,
            )
        )
        seed_db.commit()

    with h.session_factory() as db:
        pending_user = User(
            email="pending-429@example.com",
            display_name="Pending 429",
            password_hash=None,
            is_active=True,
        )
        db.add(pending_user)

        with pytest.raises(HTTPException) as exc_missing:
            check_rate_limit(db, bucket_key="iso-429-missing", limit=1, window_seconds=60, cost=2)
        assert exc_missing.value.status_code == 429
        assert exc_missing.value.headers is not None
        assert exc_missing.value.headers["Retry-After"] == "60"
        assert pending_user in db.new

        with pytest.raises(HTTPException) as exc_expired:
            check_rate_limit(db, bucket_key="iso-429-expired", limit=5, window_seconds=60, cost=6)
        assert exc_expired.value.status_code == 429
        assert exc_expired.value.headers is not None
        assert exc_expired.value.headers["Retry-After"] == "60"
        assert pending_user in db.new

        check_rate_limit(db, bucket_key="iso-429-active", limit=1, window_seconds=60, cost=1)
        with pytest.raises(HTTPException) as exc_active:
            check_rate_limit(db, bucket_key="iso-429-active", limit=1, window_seconds=60, cost=1)
        assert exc_active.value.status_code == 429
        assert exc_active.value.headers is not None
        assert int(exc_active.value.headers["Retry-After"]) >= 1
        assert pending_user in db.new

        with h.session_factory() as verify_db:
            assert (
                verify_db.scalar(select(User).where(User.email == "pending-429@example.com"))
                is None
            )

        db.commit()

    with h.session_factory() as verify_db:
        committed_user = verify_db.scalar(
            select(User).where(User.email == "pending-429@example.com")
        )
        assert committed_user is not None


@pytest.mark.postgres
def test_postgres_rate_limit_429_releases_row_lock_while_caller_session_open(
    pg_temp_db_url: str,
) -> None:
    command.upgrade(_make_alembic_config(pg_temp_db_url), "head")
    engine = create_db_engine(pg_temp_db_url)
    session_factory = create_session_factory(engine)

    try:
        with session_factory() as caller_db:
            pending_user = User(
                email="pg-pending@example.com",
                display_name="PG Pending",
                password_hash=None,
                is_active=True,
            )
            caller_db.add(pending_user)
            caller_db.flush()

            check_rate_limit(
                caller_db,
                bucket_key="pg-lock-bucket",
                limit=1,
                window_seconds=60,
                cost=1,
            )

            with pytest.raises(HTTPException) as exc_info:
                check_rate_limit(
                    caller_db,
                    bucket_key="pg-lock-bucket",
                    limit=1,
                    window_seconds=60,
                    cost=1,
                )
            assert exc_info.value.status_code == 429

            with session_factory() as contender_db:
                locked_row = contender_db.scalar(
                    select(RateLimitRecord)
                    .where(RateLimitRecord.bucket_key == "pg-lock-bucket")
                    .with_for_update(nowait=True)
                )
                assert locked_row is not None
                assert locked_row.request_count == 1
                assert (
                    contender_db.scalar(select(User).where(User.email == "pg-pending@example.com"))
                    is None
                )
                contender_db.rollback()

            assert (
                caller_db.scalar(select(User).where(User.email == "pg-pending@example.com"))
                is not None
            )
            caller_db.rollback()
    finally:
        engine.dispose()
