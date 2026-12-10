"""Database lookups and audit-event writes shared by routers."""

from __future__ import annotations

import logging
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from trip_api.db import (
    AuditEvent,
    Project,
    ProjectPhoto,
    Stage,
)

logger = logging.getLogger(__name__)


def write_audit_event(
    db: Session,
    *,
    user_id: uuid.UUID | None,
    event_type: str,
    project_id: uuid.UUID | None = None,
    metadata: dict[str, object] | None = None,
) -> AuditEvent:
    event = AuditEvent(
        user_id=user_id,
        project_id=project_id,
        event_type=event_type,
        metadata_json=dict(metadata or {}),
    )
    db.add(event)
    return event


def get_project_photos(
    db: Session,
    project_id: uuid.UUID,
    *,
    only_enabled: bool = False,
) -> list[ProjectPhoto]:
    stmt = select(ProjectPhoto).where(ProjectPhoto.project_id == project_id)
    if only_enabled:
        stmt = stmt.where(ProjectPhoto.enabled.is_(True))
    stmt = stmt.order_by(
        ProjectPhoto.taken_at_utc.asc().nulls_last(),
        ProjectPhoto.created_at.asc(),
    )
    return list(db.scalars(stmt).all())


def get_owned_project(db: Session, project_id: uuid.UUID, user_id: uuid.UUID) -> Project:
    project = db.scalar(
        select(Project).where(Project.id == project_id, Project.owner_user_id == user_id)
    )
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def get_project_stages(db: Session, project_id: uuid.UUID) -> list[Stage]:
    return list(
        db.scalars(
            select(Stage).where(Stage.project_id == project_id).order_by(Stage.stage_order.asc())
        ).all()
    )
