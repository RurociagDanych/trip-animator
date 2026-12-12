"""Build, validate and publish the Gold DuckDB of a single user."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError
from trip_api.db import User
from trip_telemetry import SummitNamesLoader

from trip_airflow.dbt_gold import materialize_gold_marts
from trip_airflow.gold import build_state
from trip_airflow.gold.build_lock import user_build_lock
from trip_airflow.gold.cleanup import delete_user_gold
from trip_airflow.gold.input_fingerprint import user_gold_input_fingerprint
from trip_airflow.gold.plan import GOLD_STALE_AFTER
from trip_airflow.gold.publish import publish_gold_duckdb
from trip_airflow.gold.refs import _list_active_stage_silver_refs
from trip_airflow.gold.validate import validate_gold_marts
from trip_airflow.runtime import AirflowRuntime

logger = logging.getLogger(__name__)


def _skipped(user_id: uuid.UUID, reason: str) -> dict[str, Any]:
    return {"status": "skipped", "reason": reason, "user_id": str(user_id)}


def _user_exists(session_factory: sessionmaker[Session], user_id: uuid.UUID) -> bool:
    # A fresh transaction selecting one column, so a deletion committed meanwhile is seen.
    with session_factory() as db:
        return db.scalar(select(User.id).where(User.id == user_id)) is not None


def _has_silver(session_factory: sessionmaker[Session], user_id: uuid.UUID) -> bool:
    with session_factory() as db:
        found = bool(_list_active_stage_silver_refs(db, user_id))
        db.rollback()
    return found


def _skip_reason(
    runtime: AirflowRuntime, user_id: uuid.UUID, fingerprint: str | None, now: datetime
) -> str | None:
    """Tell why a task that waited for a slot must not build, or None when it should.

    A second run may have planned the user while the first task was still queued; the state row
    written meanwhile (a lease, a backoff or a finished build) is the only record of that.
    """
    state = build_state.read_build_state(runtime.session_factory, user_id)
    if state is None:
        return None
    if state.next_attempt_at is not None and state.next_attempt_at > now:
        return "not_due"
    if (
        fingerprint is not None
        and state.built_input_fingerprint == fingerprint
        and state.built_at is not None
        and state.built_at > now - GOLD_STALE_AFTER
    ):
        return "up_to_date"
    return None


def _remove_gold_if_user_gone(
    runtime: AirflowRuntime, user_id: uuid.UUID, gold_dir: Path | str | None
) -> None:
    """Delete the user's Gold after a failed build when the account is gone; never raises."""
    try:
        if _user_exists(runtime.session_factory, user_id):
            return
        logger.info(
            "Removing Gold of user %s: the build failed after the account was deleted", user_id
        )
        delete_user_gold(runtime.store, user_id, gold_dir=gold_dir)
    except Exception as exc:
        logger.warning("Could not clean up Gold of user %s: %s", user_id, type(exc).__name__)


def _skip_deleted_user_or_raise(
    runtime: AirflowRuntime,
    user_id: uuid.UUID,
    gold_dir: Path | str | None,
    error: Exception,
) -> dict[str, Any]:
    """Turn a state write error caused by a concurrent account deletion into a skip.

    The write loses its row (StaleDataError) or its foreign key (IntegrityError) only when the
    account is deleted meanwhile; any other cause is re-raised and leaves the Gold alone.
    """
    if _user_exists(runtime.session_factory, user_id):
        raise error
    logger.info("Removing Gold of user %s: the account was deleted", user_id)
    delete_user_gold(runtime.store, user_id, gold_dir=gold_dir)
    return _skipped(user_id, "user_deleted")


def build_user_gold(
    runtime: AirflowRuntime,
    user_id: uuid.UUID,
    *,
    gold_dir: Path | str | None = None,
    dbt_project_dir: Path | None = None,
    summit_names: SummitNamesLoader | None = None,
    timeout_seconds: float = 120.0,
) -> dict[str, Any]:
    """Materialize, validate and publish one user's Gold DuckDB; skipped results are not failures.

    A user whose build lock is held elsewhere or who no longer exists is skipped. When the
    account disappears while the build runs, the Gold just published is removed again so deleting
    an account never leaves a Gold file behind.
    """
    with user_build_lock(runtime.engine, user_id) as acquired:
        if not acquired:
            logger.info("Skipping Gold build for user %s: another build holds the lock", user_id)
            return _skipped(user_id, "build_in_progress")
        if not _user_exists(runtime.session_factory, user_id):
            logger.info("Skipping Gold build for user %s: the account no longer exists", user_id)
            # A retry after a failed build may find files published after the account sweep.
            delete_user_gold(runtime.store, user_id, gold_dir=gold_dir)
            return _skipped(user_id, "user_missing")
        # Read before the refs: a write in between only costs one extra build, never a missed one.
        with runtime.session_factory() as db:
            fingerprint = user_gold_input_fingerprint(db, user_id, dbt_project_dir)
        if not _has_silver(runtime.session_factory, user_id):
            logger.info("Removing Gold of user %s: no Silver Parquet objects remain", user_id)
            delete_user_gold(runtime.store, user_id, gold_dir=gold_dir)
            if fingerprint is None:
                build_state.delete_build_state(runtime.session_factory, user_id)
            else:
                # The fingerprint counts keys the build ignores (such as blank ones); recording
                # it as built stops the planner from cleaning up this user every minute.
                try:
                    build_state.record_build_success(
                        runtime.session_factory, user_id, fingerprint, build_state.utcnow()
                    )
                except (IntegrityError, StaleDataError) as exc:
                    return _skip_deleted_user_or_raise(runtime, user_id, gold_dir, exc)
            return {**_skipped(user_id, "no_silver"), "gold_removed": True}

        attempt_at = build_state.utcnow()
        reason = _skip_reason(runtime, user_id, fingerprint, attempt_at)
        if reason is not None:
            logger.info("Skipping Gold build for user %s: %s", user_id, reason)
            return _skipped(user_id, reason)
        try:
            build_state.record_attempt_start(runtime.session_factory, user_id, attempt_at)
        except (IntegrityError, StaleDataError) as exc:
            return _skip_deleted_user_or_raise(runtime, user_id, gold_dir, exc)

        try:
            with runtime.session_factory() as db:
                materialized = materialize_gold_marts(
                    db,
                    runtime.store,
                    user_id,
                    gold_dir=gold_dir,
                    dbt_project_dir=dbt_project_dir,
                    timeout_seconds=timeout_seconds,
                    summit_names=summit_names,
                )
            stage_count = int(materialized["silver_count"])
            validate_gold_marts(
                user_id=user_id, gold_dir=gold_dir, expected_stage_count=stage_count
            )
            published = publish_gold_duckdb(
                runtime.store, user_id, gold_dir=gold_dir, dbt_project_dir=dbt_project_dir
            )

            if not _user_exists(runtime.session_factory, user_id):
                logger.info(
                    "Removing Gold of user %s: the account was deleted during the build", user_id
                )
                delete_user_gold(runtime.store, user_id, gold_dir=gold_dir)
                return _skipped(user_id, "user_deleted")
            try:
                if materialized["missing_unchanged_stage_ids"]:
                    build_state.record_build_partial(
                        runtime.session_factory,
                        user_id,
                        build_state.SILVER_MISSING_ERROR_CLASS,
                        build_state.utcnow(),
                    )
                else:
                    build_state.record_build_success(
                        runtime.session_factory, user_id, fingerprint, build_state.utcnow()
                    )
            except (IntegrityError, StaleDataError) as exc:
                return _skip_deleted_user_or_raise(runtime, user_id, gold_dir, exc)
        except Exception as exc:
            build_state.record_error_class(
                runtime.session_factory, user_id, type(exc).__name__, build_state.utcnow()
            )
            _remove_gold_if_user_gone(runtime, user_id, gold_dir)
            raise

    return {
        "status": "success",
        "user_id": str(user_id),
        "stage_count": stage_count,
        "published": bool(published.get("published")),
        "downloaded_count": materialized["downloaded_count"],
        "cached_count": materialized["cached_count"],
        "skipped_count": materialized["skipped_count"],
    }
