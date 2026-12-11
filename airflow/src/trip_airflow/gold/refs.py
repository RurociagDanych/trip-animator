"""Active stage Silver references read from Postgres."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session
from trip_api.db import Stage


@dataclass(frozen=True, slots=True)
class SilverParquetRef:
    """Validated Silver Parquet object reference."""

    key: str
    project_id: str
    stage_id: str


def _list_active_stage_silver_refs(db: Session) -> list[SilverParquetRef]:
    rows = db.execute(
        select(Stage.project_id, Stage.id, Stage.silver_object_key)
        .where(Stage.silver_object_key != "")
        .order_by(Stage.project_id.asc(), Stage.id.asc())
    ).all()
    refs: list[SilverParquetRef] = []
    for project_id, stage_id, key in rows:
        clean_key = key.strip()
        if not clean_key:
            continue
        refs.append(
            SilverParquetRef(
                key=clean_key,
                project_id=str(project_id),
                stage_id=str(stage_id),
            )
        )
    return refs


def _current_silver_key(db: Session, stage_id: str) -> str | None:
    """Re-read a stage's current Silver key; None when the stage is gone or has no Silver."""
    key = db.execute(
        select(Stage.silver_object_key).where(Stage.id == uuid.UUID(stage_id))
    ).scalar_one_or_none()
    # Do not hold a transaction open across the remaining downloads.
    db.rollback()
    return key.strip() if key and key.strip() else None


def discover_silver_parquets(db: Session) -> dict[str, int]:
    """Discover active stage Silver GeoParquet keys from Postgres and return XCom counts."""
    refs = _list_active_stage_silver_refs(db)
    return {
        "silver_count": len(refs),
        "stage_ids_count": len({ref.stage_id for ref in refs}),
        "project_ids_count": len({ref.project_id for ref in refs}),
    }
