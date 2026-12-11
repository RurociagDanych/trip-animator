from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from trip_airflow.gold.build_lock import user_build_lock

pytestmark = pytest.mark.postgres


@pytest.fixture
def pg_engine() -> Iterator[Engine]:
    url = os.environ.get("TEST_POSTGRES_URL", "")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is not set")
    sa_url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(sa_url, pool_size=4)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        engine.dispose()
        pytest.skip(f"PostgreSQL test database is unreachable: {type(exc).__name__}")
    yield engine
    engine.dispose()


def test_a_second_build_for_the_same_user_cannot_take_the_lock(pg_engine: Engine) -> None:
    user_id = uuid.uuid4()
    with user_build_lock(pg_engine, user_id) as first:
        assert first is True
        with user_build_lock(pg_engine, user_id) as second:
            assert second is False


def test_builds_for_different_users_do_not_block_each_other(pg_engine: Engine) -> None:
    with user_build_lock(pg_engine, uuid.uuid4()) as first:
        with user_build_lock(pg_engine, uuid.uuid4()) as second:
            assert (first, second) == (True, True)


def test_the_lock_is_released_when_the_build_fails(pg_engine: Engine) -> None:
    user_id = uuid.uuid4()
    with pytest.raises(RuntimeError):
        with user_build_lock(pg_engine, user_id) as acquired:
            assert acquired is True
            raise RuntimeError("build failed")
    with user_build_lock(pg_engine, user_id) as again:
        assert again is True


def test_the_lock_holds_no_transaction_while_it_is_taken(pg_engine: Engine) -> None:
    with user_build_lock(pg_engine, uuid.uuid4()) as acquired:
        assert acquired is True
        with pg_engine.connect() as probe:
            idle = probe.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND state = 'idle in transaction'"
                )
            ).scalar()
    assert idle == 0
