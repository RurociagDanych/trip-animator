"""Read and write the per-user Gold build state that drives the planner."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker
from trip_api.gold_build_state import GoldBuildState

logger = logging.getLogger(__name__)

GOLD_BACKOFF_MAX = timedelta(minutes=60)
# Execution timeout of the build task: the lease an attempt holds before its backoff starts.
GOLD_BUILD_TIMEOUT = timedelta(minutes=45)
INTERRUPTED_ERROR_CLASS = "Interrupted"
SILVER_MISSING_ERROR_CLASS = "SilverMissing"


def utcnow() -> datetime:
    """Current UTC time; a module attribute so tests can pin the clock."""
    return datetime.now(UTC)


def backoff_delay(consecutive_failures: int) -> timedelta:
    """Wait after the n-th consecutive failure: 2, 4, 8, ... minutes, capped at an hour."""
    return min(timedelta(minutes=2**consecutive_failures), GOLD_BACKOFF_MAX)


def as_utc(value: datetime | None) -> datetime | None:
    """Attach UTC to naive datetimes, which SQLite returns; Postgres returns aware ones."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


@dataclass(frozen=True)
class BuildStateSnapshot:
    """Plain copy of a state row, safe to use after its transaction ended."""

    built_input_fingerprint: str | None
    built_at: datetime | None
    next_attempt_at: datetime | None


def read_build_state(
    session_factory: sessionmaker[Session], user_id: uuid.UUID
) -> BuildStateSnapshot | None:
    """Read a user's state row in a fresh transaction, or None when there is none."""
    with session_factory() as db:
        row = db.execute(
            select(
                GoldBuildState.built_input_fingerprint,
                GoldBuildState.built_at,
                GoldBuildState.next_attempt_at,
            ).where(GoldBuildState.user_id == user_id)
        ).one_or_none()
    if row is None:
        return None
    return BuildStateSnapshot(row[0], as_utc(row[1]), as_utc(row[2]))


def _get_or_create(db: Session, user_id: uuid.UUID) -> GoldBuildState:
    state = db.get(GoldBuildState, user_id)
    if state is None:
        state = GoldBuildState(user_id=user_id, consecutive_failures=0)
        db.add(state)
    return state


def record_attempt_start(
    session_factory: sessionmaker[Session], user_id: uuid.UUID, now: datetime
) -> None:
    """Count the attempt as failed up front, so a killed build needs no cleanup write.

    The attempt holds a lease of the build timeout before the backoff starts, so a build that
    is still running (or was killed at the timeout) is not planned again meanwhile.
    """
    with session_factory() as db:
        state = _get_or_create(db, user_id)
        state.consecutive_failures = (state.consecutive_failures or 0) + 1
        state.last_attempt_at = now
        state.next_attempt_at = now + GOLD_BUILD_TIMEOUT + backoff_delay(state.consecutive_failures)
        state.last_error_class = INTERRUPTED_ERROR_CLASS
        db.commit()


def record_build_success(
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    fingerprint: str | None,
    now: datetime,
) -> None:
    """Store the fingerprint read before the build and clear the backoff.

    Raises IntegrityError when the account was deleted meanwhile and the row cannot be written.
    """
    with session_factory() as db:
        state = _get_or_create(db, user_id)
        state.built_input_fingerprint = fingerprint
        state.built_at = now
        state.consecutive_failures = 0
        state.next_attempt_at = None
        state.last_error_class = None
        db.commit()


def _end_lease(state: GoldBuildState, error_class: str, now: datetime) -> None:
    state.last_error_class = error_class[:200]
    state.next_attempt_at = now + backoff_delay(state.consecutive_failures)


def record_build_partial(
    session_factory: sessionmaker[Session], user_id: uuid.UUID, error_class: str, now: datetime
) -> None:
    """Keep the stored fingerprint and the failure count of a build that skipped Silver.

    The Gold was published, but a stage it should contain is missing, so the user must stay
    planned (after the backoff) instead of waiting for the staleness rule. built_at is set
    because a Gold exists now; planning still follows the fingerprint mismatch.
    """
    with session_factory() as db:
        state = db.get(GoldBuildState, user_id)
        if state is None:
            return
        state.built_at = now
        _end_lease(state, error_class, now)
        db.commit()


def record_error_class(
    session_factory: sessionmaker[Session], user_id: uuid.UUID, error_class: str, now: datetime
) -> None:
    """Best effort: keep the class name of a caught failure and start its backoff at `now`."""
    try:
        with session_factory() as db:
            state = db.get(GoldBuildState, user_id)
            if state is not None:
                _end_lease(state, error_class, now)
                db.commit()
    except Exception as exc:
        logger.warning("Could not record the Gold build error of user %s: %s", user_id, exc)


def delete_build_state(session_factory: sessionmaker[Session], user_id: uuid.UUID) -> None:
    """Forget a user's build state, for users whose Gold was removed."""
    with session_factory() as db:
        db.execute(delete(GoldBuildState).where(GoldBuildState.user_id == user_id))
        db.commit()
