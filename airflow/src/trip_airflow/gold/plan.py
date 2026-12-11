"""Pick which users' Gold to build in this minute and run the planner's housekeeping."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session
from trip_api.gold_build_state import GoldBuildState
from trip_object_store import ObjectStore

from trip_airflow.gold.cleanup import remove_legacy_shared_gold, remove_orphan_user_dirs
from trip_airflow.gold.input_fingerprint import all_gold_input_fingerprints

logger = logging.getLogger(__name__)

GOLD_MAX_USERS_PER_RUN = 4
GOLD_STALE_BUILDS_PER_RUN = 2
GOLD_STALE_AFTER = timedelta(hours=24)

_EPOCH = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True)
class _BuildState:
    """Plain copy of a state row: ORM objects expire on rollback and would reload per access."""

    built_input_fingerprint: str | None
    built_at: datetime | None
    last_attempt_at: datetime | None
    next_attempt_at: datetime | None


def _load_states(db: Session) -> dict[uuid.UUID, _BuildState]:
    rows = db.execute(
        select(
            GoldBuildState.user_id,
            GoldBuildState.built_input_fingerprint,
            GoldBuildState.built_at,
            GoldBuildState.last_attempt_at,
            GoldBuildState.next_attempt_at,
        )
    ).all()
    return {row[0]: _BuildState(*row[1:]) for row in rows}


def _as_utc(value: datetime | None) -> datetime | None:
    # SQLite returns naive datetimes; Postgres returns aware ones.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _schema_prefix(fingerprint: str) -> str:
    return fingerprint.split(":", 1)[0]


def _housekeeping(
    db: Session,
    store: ObjectStore,
    gold_dir: Path | str | None,
    fingerprints: dict[uuid.UUID, str],
    states: dict[uuid.UUID, _BuildState],
) -> None:
    """Sweep orphan directories and the legacy shared Gold; a failure never blocks planning."""
    try:
        remove_orphan_user_dirs(db, gold_dir)
    except Exception as exc:
        logger.warning("Orphan Gold directory sweep failed: %s", type(exc).__name__)
    # A run builds only some users, so "no task failed" no longer means everyone was built.
    everyone_built = bool(fingerprints) and all(
        uid in states and states[uid].built_at is not None for uid in fingerprints
    )
    if not everyone_built:
        return
    try:
        remove_legacy_shared_gold(store, gold_dir=gold_dir)
    except Exception as exc:
        logger.warning("Legacy shared Gold removal failed: %s", type(exc).__name__)


def plan_gold_builds(
    db: Session,
    store: ObjectStore,
    *,
    now: datetime,
    gold_dir: Path | str | None = None,
    dbt_project_dir: Path | None = None,
) -> list[uuid.UUID]:
    """Return the users to build now: changed first, then stale, within the per-run caps.

    A user changed when the Gold Input Fingerprint differs from the built one, was never built,
    or has a state row but no stage Silver left (its Gold is removed). A user is stale when the
    last build is older than a day. Users in failure backoff are skipped.
    """
    fingerprints = all_gold_input_fingerprints(db, dbt_project_dir)
    states = _load_states(db)
    db.rollback()
    _housekeeping(db, store, gold_dir, fingerprints, states)

    # Tier 0: Silver really changed. Tier 1: first build, schema version bump or cleanup, which
    # can be a whole wave that must not delay a user's fresh Silver change.
    changed: list[tuple[int, datetime, uuid.UUID]] = []
    stale: list[tuple[datetime, uuid.UUID]] = []
    for user_id, existing in states.items():
        if user_id not in fingerprints:
            changed.append((1, _as_utc(existing.last_attempt_at) or _EPOCH, user_id))
    for user_id, fingerprint in fingerprints.items():
        state = states.get(user_id)
        built_at = _as_utc(state.built_at) if state is not None else None
        if state is None or state.built_input_fingerprint != fingerprint or built_at is None:
            last_attempt = _as_utc(state.last_attempt_at) if state is not None else None
            built = state.built_input_fingerprint if state is not None else None
            real_change = (
                built is not None
                and built != fingerprint
                and _schema_prefix(built) == _schema_prefix(fingerprint)
            )
            changed.append((0 if real_change else 1, last_attempt or _EPOCH, user_id))
        elif built_at < now - GOLD_STALE_AFTER:
            stale.append((built_at, user_id))

    def _eligible(user_id: uuid.UUID) -> bool:
        state = states.get(user_id)
        next_attempt = _as_utc(state.next_attempt_at) if state is not None else None
        return next_attempt is None or next_attempt <= now

    ordered = [uid for _, _, uid in sorted(changed) if _eligible(uid)]
    ordered += [uid for _, uid in sorted(stale) if _eligible(uid)][:GOLD_STALE_BUILDS_PER_RUN]
    return ordered[:GOLD_MAX_USERS_PER_RUN]
