from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import AirflowTaskHarness
from sqlalchemy import create_engine, delete, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker
from test_gold_per_user_build import _write_marker_db
from trip_airflow.gold import user_build
from trip_airflow.gold.layout import user_gold_db_path, user_gold_dir
from trip_airflow.gold.user_build import build_user_gold
from trip_airflow.runtime import AirflowRuntime
from trip_api.db import Base, Project, Stage, User
from trip_api.gold_build_state import GoldBuildState

pytestmark = pytest.mark.postgres


@pytest.fixture
def pg_engine() -> Iterator[Engine]:
    import psycopg
    from psycopg import sql

    url = os.environ.get("TEST_POSTGRES_URL", "")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is not set")
    name = f"trip_del_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(url, connect_timeout=3, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    base, _, _ = url.rpartition("/")
    engine = create_engine(
        f"{base}/{name}".replace("postgresql://", "postgresql+psycopg://", 1), pool_size=6
    )
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()
        with psycopg.connect(url, connect_timeout=3, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


def _wait_for_a_lock_wait(engine: Engine) -> None:
    deadline = time.monotonic() + 15
    with engine.connect() as probe:
        while time.monotonic() < deadline:
            blocked = probe.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            ).scalar()
            probe.rollback()
            if blocked:
                return
            time.sleep(0.05)
    raise AssertionError("the build never blocked on the account deletion")


def test_an_account_deleted_while_the_state_write_waits_removes_the_gold(
    pg_engine: Engine,
    airflow_harness: AirflowTaskHarness,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = sessionmaker(pg_engine, expire_on_commit=False)
    with factory() as db:
        user = User(email="gone@example.com", display_name="gone", password_hash="x")
        db.add(user)
        db.flush()
        project = Project(owner_user_id=user.id, title="p", settings_json={})
        db.add(project)
        db.flush()
        db.add(
            Stage(
                project_id=project.id,
                source_type="gpx",
                name="s",
                stage_order=1,
                bronze_object_key="",
                silver_object_key="silver/gone.parquet",
                point_count=3,
                distance_m=1.0,
            )
        )
        db.commit()
        user_id = user.id
    gold_dir = tmp_path / "gold"
    runtime = AirflowRuntime(
        settings=airflow_harness.settings,
        engine=pg_engine,
        session_factory=factory,
        store=airflow_harness.store,
    )
    deleter = pg_engine.connect()
    deleter_tx = deleter.begin()

    def _materialize(*_: Any, **__: Any) -> dict[str, Any]:
        _write_marker_db(user_gold_db_path(gold_dir, user_id), stages=1)
        return {
            "silver_count": 1,
            "downloaded_count": 1,
            "cached_count": 0,
            "skipped_count": 0,
            "missing_unchanged_stage_ids": [],
        }

    def _publish_while_the_account_deletion_holds_the_state_row(
        *_: Any, **__: Any
    ) -> dict[str, Any]:
        deleter.execute(delete(GoldBuildState).where(GoldBuildState.user_id == user_id))
        return {"published": False}

    monkeypatch.setattr(user_build, "materialize_gold_marts", _materialize)
    monkeypatch.setattr(user_build, "validate_gold_marts", lambda **_: None)
    monkeypatch.setattr(
        user_build, "publish_gold_duckdb", _publish_while_the_account_deletion_holds_the_state_row
    )
    outcome: dict[str, Any] = {}

    def _build() -> None:
        try:
            outcome["result"] = build_user_gold(runtime, user_id, gold_dir=gold_dir)
        except BaseException as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=_build)
    thread.start()
    try:
        _wait_for_a_lock_wait(pg_engine)
        deleter.execute(delete(Stage).where(Stage.project_id == project.id))
        deleter.execute(delete(Project).where(Project.id == project.id))
        deleter.execute(delete(User).where(User.id == user_id))
        deleter_tx.commit()
    finally:
        thread.join(timeout=30)
        deleter.close()

    assert "error" not in outcome, repr(outcome.get("error"))
    assert outcome["result"]["reason"] == "user_deleted"
    assert not user_gold_dir(gold_dir, user_id).exists()
