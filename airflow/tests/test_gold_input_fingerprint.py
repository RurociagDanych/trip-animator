from __future__ import annotations

import os
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from conftest import SAMPLE_GPX, AirflowTaskHarness
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session, sessionmaker
from trip_airflow.gold.input_fingerprint import (
    all_gold_input_fingerprints,
    user_gold_input_fingerprint,
)
from trip_api.db import Base, Project, Stage, User, VaultActivity


def _dbt_dir(tmp_path: Path, version: int) -> Path:
    project = tmp_path / f"dbt_v{version}"
    project.mkdir(exist_ok=True)
    (project / "dbt_project.yml").write_text(
        f"name: x\nvars:\n  gold_schema_version: {version}\n", encoding="utf-8"
    )
    return project


def _fp(h: AirflowTaskHarness, user_id: uuid.UUID, dbt_dir: Path) -> str | None:
    with h.session_factory() as db:
        return user_gold_input_fingerprint(db, user_id, dbt_dir)


def _setup(h: AirflowTaskHarness) -> tuple[User, Project, Stage]:
    user = h.create_user("fp@example.com")
    project = h.create_project(user.id)
    stage = h.ingest_sample_stage(project)
    return user, project, stage


def test_the_fingerprint_is_stable_and_formatted_for_unchanged_rows(
    airflow_harness: AirflowTaskHarness, tmp_path: Path
) -> None:
    user, _, _ = _setup(airflow_harness)
    dbt_dir = _dbt_dir(tmp_path, 7)
    first = _fp(airflow_harness, user.id, dbt_dir)
    assert first is not None
    assert re.fullmatch(r"g7:1:[0-9a-f]{64}", first)
    assert _fp(airflow_harness, user.id, dbt_dir) == first


def test_a_user_without_stage_silver_has_no_fingerprint(
    airflow_harness: AirflowTaskHarness, tmp_path: Path
) -> None:
    user = airflow_harness.create_user("empty@example.com")
    airflow_harness.create_project(user.id)
    assert _fp(airflow_harness, user.id, _dbt_dir(tmp_path, 1)) is None
    with airflow_harness.session_factory() as db:
        assert all_gold_input_fingerprints(db, _dbt_dir(tmp_path, 1)) == {}


def test_a_new_stage_changes_the_fingerprint(
    airflow_harness: AirflowTaskHarness, tmp_path: Path
) -> None:
    user, project, _ = _setup(airflow_harness)
    dbt_dir = _dbt_dir(tmp_path, 1)
    before = _fp(airflow_harness, user.id, dbt_dir)
    airflow_harness.ingest_sample_stage(
        project, name="Second", gpx_bytes=SAMPLE_GPX.replace(b"2000-01-01", b"2000-01-05")
    )
    after = _fp(airflow_harness, user.id, dbt_dir)
    assert after != before
    assert after is not None and after.startswith("g1:2:")


def test_a_deleted_stage_changes_the_fingerprint(
    airflow_harness: AirflowTaskHarness, tmp_path: Path
) -> None:
    user, project, _ = _setup(airflow_harness)
    dbt_dir = _dbt_dir(tmp_path, 1)
    second = airflow_harness.ingest_sample_stage(
        project, name="Second", gpx_bytes=SAMPLE_GPX.replace(b"2000-01-01", b"2000-01-05")
    )
    before = _fp(airflow_harness, user.id, dbt_dir)
    with airflow_harness.session_factory() as db:
        db.delete(db.get(Stage, second.id))
        db.commit()
    assert _fp(airflow_harness, user.id, dbt_dir) != before


def test_a_rotated_silver_key_changes_the_fingerprint(
    airflow_harness: AirflowTaskHarness, tmp_path: Path
) -> None:
    user, _, stage = _setup(airflow_harness)
    dbt_dir = _dbt_dir(tmp_path, 1)
    before = _fp(airflow_harness, user.id, dbt_dir)
    with airflow_harness.session_factory() as db:
        db.execute(
            update(Stage)
            .where(Stage.id == stage.id)
            .values(silver_object_key=stage.silver_object_key + ".rotated")
        )
        db.commit()
    assert _fp(airflow_harness, user.id, dbt_dir) != before


def test_a_schema_version_bump_changes_the_fingerprint(
    airflow_harness: AirflowTaskHarness, tmp_path: Path
) -> None:
    user, _, _ = _setup(airflow_harness)
    assert _fp(airflow_harness, user.id, _dbt_dir(tmp_path, 1)) != _fp(
        airflow_harness, user.id, _dbt_dir(tmp_path, 2)
    )


def test_rename_activity_type_and_vault_only_writes_do_not_change_it(
    airflow_harness: AirflowTaskHarness, tmp_path: Path
) -> None:
    user, _, stage = _setup(airflow_harness)
    dbt_dir = _dbt_dir(tmp_path, 1)
    before = _fp(airflow_harness, user.id, dbt_dir)
    with airflow_harness.session_factory() as db:
        db.execute(
            update(Stage).where(Stage.id == stage.id).values(name="Renamed", activity_type="hiking")
        )
        db.add(
            VaultActivity(
                user_id=user.id,
                source_provider="strava",
                external_activity_id="999",
                name="Vault only",
                started_at=datetime.now(UTC),
                local_date=date.today(),
                silver_object_key=f"vault/{user.id}/999.parquet",
            )
        )
        db.commit()
    assert _fp(airflow_harness, user.id, dbt_dir) == before


def test_users_are_fingerprinted_independently(
    airflow_harness: AirflowTaskHarness, tmp_path: Path
) -> None:
    alice, _, _ = _setup(airflow_harness)
    bob = airflow_harness.create_user("bob@example.com")
    bob_project = airflow_harness.create_project(bob.id)
    dbt_dir = _dbt_dir(tmp_path, 1)
    alice_before = _fp(airflow_harness, alice.id, dbt_dir)
    airflow_harness.ingest_sample_stage(bob_project)
    assert _fp(airflow_harness, alice.id, dbt_dir) == alice_before
    with airflow_harness.session_factory() as db:
        every = all_gold_input_fingerprints(db, dbt_dir)
    assert set(every) == {alice.id, bob.id}
    assert every[alice.id] == alice_before


@pytest.fixture
def pg_session_factory() -> Iterator[sessionmaker[Session]]:
    import psycopg
    from psycopg import sql

    url = os.environ.get("TEST_POSTGRES_URL", "")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is not set")
    name = f"trip_fp_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(url, connect_timeout=3, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    base, _, _ = url.rpartition("/")
    engine = create_engine(f"{base}/{name}".replace("postgresql://", "postgresql+psycopg://", 1))
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()
        with psycopg.connect(url, connect_timeout=3, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


@pytest.mark.postgres
def test_the_postgres_and_python_fingerprints_are_identical(
    pg_session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    from trip_airflow.gold import input_fingerprint as module

    dbt_dir = _dbt_dir(tmp_path, 3)
    with pg_session_factory() as db:
        users = [
            User(email=f"u{i}@example.com", display_name="u", password_hash="x") for i in range(3)
        ]
        db.add_all(users)
        db.flush()
        for i, user in enumerate(users[:2]):
            for p in range(2):
                project = Project(owner_user_id=user.id, title=f"p{p}", settings_json={})
                db.add(project)
                db.flush()
                for s in range(2 + i):
                    db.add(
                        Stage(
                            project_id=project.id,
                            source_type="gpx",
                            name=f"s{s}",
                            stage_order=s,
                            bronze_object_key="",
                            point_count=3,
                            distance_m=1.0,
                            silver_object_key=f"silver/{project.id}/é-{s}.parquet",
                        )
                    )
                db.add(
                    Stage(
                        project_id=project.id,
                        source_type="gpx",
                        name="nosilver",
                        stage_order=99,
                        bronze_object_key="",
                        point_count=3,
                        distance_m=1.0,
                        silver_object_key="",
                    )
                )
        db.commit()
        pg_all = module.all_gold_input_fingerprints(db, dbt_dir)
        py_all = module._python_fingerprints(db, 3)
        assert len(pg_all) == 2
        assert pg_all == py_all
        for user in users:
            assert module.user_gold_input_fingerprint(db, user.id, dbt_dir) == pg_all.get(user.id)
            assert module._python_fingerprints(db, 3, user.id) == {
                k: v for k, v in py_all.items() if k == user.id
            }
        rows = db.execute(select(Stage.id)).all()
        assert rows
