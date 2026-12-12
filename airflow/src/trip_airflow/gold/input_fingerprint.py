"""Gold Input Fingerprint: a digest of exactly the stage Silver references a Gold build reads."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.orm import Session
from trip_api.db import Project, Stage

from trip_airflow.gold.validate import _dbt_gold_schema_version

# Same filter and the same raw key as the build's refs (`refs.py`), so a key the build would
# ignore never triggers a rebuild. Ordering by uuid matches Python's UUID ordering.
_POSTGRES_FINGERPRINTS = """
SELECT p.owner_user_id, count(*),
       encode(sha256(convert_to(string_agg(
           p.id::text || '|' || s.id::text || '|' || s.silver_object_key,
           E'\\n' ORDER BY p.id, s.id), 'UTF8')), 'hex')
FROM stages s JOIN projects p ON p.id = s.project_id
WHERE s.silver_object_key <> ''{user_filter}
GROUP BY p.owner_user_id
"""


def _format(schema_version: int, stage_count: int, digest: str) -> str:
    return f"g{schema_version}:{stage_count}:{digest}"


def _postgres_fingerprints(
    db: Session, schema_version: int, user_id: uuid.UUID | None
) -> dict[uuid.UUID, str]:
    user_filter = " AND p.owner_user_id = :user_id" if user_id is not None else ""
    params = {"user_id": user_id} if user_id is not None else {}
    rows = db.execute(text(_POSTGRES_FINGERPRINTS.format(user_filter=user_filter)), params).all()
    return {owner: _format(schema_version, count, digest) for owner, count, digest in rows}


def _python_fingerprints(
    db: Session, schema_version: int, user_id: uuid.UUID | None = None
) -> dict[uuid.UUID, str]:
    """Compute the Postgres aggregate in Python for dialects without ordered string_agg."""
    query = (
        select(Project.owner_user_id, Stage.project_id, Stage.id, Stage.silver_object_key)
        .join(Project, Project.id == Stage.project_id)
        .where(Stage.silver_object_key != "")
    )
    if user_id is not None:
        query = query.where(Project.owner_user_id == user_id)
    lines: dict[uuid.UUID, list[tuple[uuid.UUID, uuid.UUID, str]]] = {}
    for owner, project_id, stage_id, key in db.execute(query).all():
        lines.setdefault(owner, []).append((project_id, stage_id, key))
    result: dict[uuid.UUID, str] = {}
    for owner, rows in lines.items():
        rows.sort(key=lambda row: (row[0], row[1]))
        text_value = "\n".join(f"{project}|{stage}|{key}" for project, stage, key in rows)
        digest = hashlib.sha256(text_value.encode("utf-8")).hexdigest()
        result[owner] = _format(schema_version, len(rows), digest)
    return result


def _fingerprints(
    db: Session, user_id: uuid.UUID | None, dbt_project_dir: Path | None
) -> dict[uuid.UUID, str]:
    schema_version = _dbt_gold_schema_version(dbt_project_dir)
    try:
        if db.get_bind().dialect.name == "postgresql":
            return _postgres_fingerprints(db, schema_version, user_id)
        return _python_fingerprints(db, schema_version, user_id)
    finally:
        # Do not keep a transaction open across the build that follows.
        db.rollback()


def all_gold_input_fingerprints(
    db: Session, dbt_project_dir: Path | None = None
) -> dict[uuid.UUID, str]:
    """Map every user owning stage Silver to the fingerprint of that Silver."""
    return _fingerprints(db, None, dbt_project_dir)


def user_gold_input_fingerprint(
    db: Session, user_id: uuid.UUID, dbt_project_dir: Path | None = None
) -> str | None:
    """Return one user's fingerprint, or None when the user has no stage Silver."""
    return _fingerprints(db, user_id, dbt_project_dir).get(user_id)
