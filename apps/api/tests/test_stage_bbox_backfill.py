from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
from trip_api.db import Project, Stage, User, VaultActivity, create_db_engine
from trip_api.security import hash_password

_API_DIR = Path(__file__).resolve().parents[1]
_BOX = {"min_lat": 46.1, "max_lat": 46.9, "min_lon": 7.1, "max_lon": 7.9}


def _config(db_url: str) -> Config:
    cfg = Config(str(_API_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_API_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def _stage(project_id: uuid.UUID, order: int, vault_id: uuid.UUID | None, **box: float) -> Stage:
    return Stage(
        id=uuid.uuid4(),
        project_id=project_id,
        source_type="strava",
        source_format="strava",
        name=f"stage {order}",
        stage_order=order,
        bronze_object_key=f"bronze/{order}",
        silver_object_key=f"silver/{order}",
        point_count=3,
        distance_m=1000.0,
        vault_activity_id=vault_id,
        **box,
    )


def _activity(user_id: uuid.UUID, **box: float | None) -> VaultActivity:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return VaultActivity(
        id=uuid.uuid4(),
        user_id=user_id,
        source_provider="strava",
        external_activity_id=str(uuid.uuid4()),
        name="ride",
        started_at=now,
        local_date=date(2026, 1, 1),
        has_gps=True,
        **box,
    )


def assert_backfill_fills_only_null_boxes(db_url: str) -> None:
    cfg = _config(db_url)
    command.upgrade(cfg, "0016_weather_cache_and_sync_jobs")
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0016_weather_cache_and_sync_jobs")
    engine = create_db_engine(db_url)
    try:
        sf = sessionmaker(engine, expire_on_commit=False)
        own_box = {"min_lat": 1.0, "max_lat": 2.0, "min_lon": 3.0, "max_lon": 4.0}
        with sf() as db:
            user = User(
                email="bbox@example.test",
                display_name="bbox",
                password_hash=hash_password("correct-horse-battery-staple"),
                is_active=True,
            )
            db.add(user)
            db.flush()
            project = Project(owner_user_id=user.id, title="p")
            db.add(project)
            db.flush()
            boxed = _activity(user.id, **_BOX)
            unboxed = _activity(user.id)
            db.add_all([boxed, unboxed])
            db.flush()
            stages = {
                "null": _stage(project.id, 1, boxed.id),
                "set": _stage(project.id, 2, boxed.id, **own_box),
                "vault_without_box": _stage(project.id, 3, unboxed.id),
                "unlinked": _stage(project.id, 4, None),
            }
            db.add_all(stages.values())
            db.commit()
            ids = {name: stage.id for name, stage in stages.items()}

        command.upgrade(cfg, "head")

        def box_of(name: str) -> dict[str, float | None]:
            with sf() as db:
                stage = db.scalars(select(Stage).where(Stage.id == ids[name])).one()
                return {key: getattr(stage, key) for key in _BOX}

        assert box_of("null") == _BOX
        assert box_of("set") == own_box
        assert box_of("vault_without_box") == dict.fromkeys(_BOX)
        assert box_of("unlinked") == dict.fromkeys(_BOX)
    finally:
        engine.dispose()


def test_backfill_fills_null_stage_boxes_from_the_vault_activity_on_sqlite(tmp_path: Path) -> None:
    assert_backfill_fills_only_null_boxes(f"sqlite:///{tmp_path / 'bbox.db'}")
