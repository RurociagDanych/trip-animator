"""Airflow-owned scheduling and bounded execution for Strava Vault syncs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from trip_api.config import Settings, object_store_config
from trip_api.db import OAuthConnection, User, VaultSyncState
from trip_api.ingest import process_pending_ingest_jobs
from trip_api.library_enrichment import enqueue_library_enrichment
from trip_api.reuse_backfill import backfill_reuse_verifications
from trip_api.vault_sync import (
    completed_sync_reference_at,
    process_pending_vault_syncs,
    start_or_resume_strava_vault_sync_with_result,
)
from trip_object_store import build_object_store


def discover_queue_and_process_vault_syncs(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    now: datetime | None = None,
    batch_size: int = 5,
    max_pages_per_sync: int = 2,
    http_client_factory: Callable[[], httpx.Client] | None = None,
) -> dict[str, int]:
    """Queue due Daily Sync work and advance bounded Vault sync and ingest queues."""
    current_time = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    daily_interval = timedelta(seconds=settings.strava_daily_sync_interval_s)
    counters = {
        "connections_discovered": 0,
        "backfills_queued": 0,
        "incrementals_queued": 0,
        "syncs_claimed": 0,
        "syncs_completed": 0,
        "syncs_rate_limited": 0,
        "syncs_requeued": 0,
        "syncs_failed": 0,
        "enrichment_jobs_queued": 0,
        "ingest_jobs_claimed": 0,
        "ingest_jobs_succeeded": 0,
        "ingest_jobs_ignored": 0,
        "ingest_jobs_failed": 0,
        "ingest_jobs_deferred": 0,
        "reuse_backfill_verified": 0,
        "reuse_backfill_failed": 0,
    }

    with session_factory() as db:
        user_ids = list(
            db.scalars(
                select(OAuthConnection.user_id)
                .join(User, OAuthConnection.user_id == User.id)
                .where(OAuthConnection.provider == "strava", User.is_active.is_(True))
                .order_by(OAuthConnection.user_id)
            ).all()
        )
        counters["connections_discovered"] = len(user_ids)

        for user_id in user_ids:
            state = db.scalar(
                select(VaultSyncState).where(
                    VaultSyncState.user_id == user_id,
                    VaultSyncState.provider == "strava",
                )
            )
            if state is None:
                mode = "full_backfill"
            elif state.status in {"queued", "running", "rate_limited"}:
                continue
            elif state.status in {"idle", "completed"} and state.backfill_completed_at is None:
                # Idle rows come from GPX-first vault_version bumps; completed rows without
                # history come from old incremental-only runs. Completion sets the timestamp.
                mode = "full_backfill"
            elif state.backfill_completed_at is None:
                # Failed incomplete backfills require manual retry, never automatic re-queueing.
                continue
            elif state.status == "failed":
                failure_ref = state.last_failed_at or state.started_at
                if failure_ref is None or _as_utc(failure_ref) + daily_interval <= current_time:
                    mode = "incremental"
                else:
                    continue
            elif state.status == "completed":
                completed_ref = completed_sync_reference_at(state)
                if (
                    completed_ref is not None
                    and _as_utc(completed_ref) + daily_interval <= current_time
                ):
                    mode = "incremental"
                else:
                    continue
            else:
                continue

            _state, enqueued = start_or_resume_strava_vault_sync_with_result(
                db,
                settings,
                user_id=user_id,
                mode=mode,
                now=current_time,
                charge_manual_budget=False,
            )
            if enqueued:
                counters[
                    "backfills_queued" if mode == "full_backfill" else "incrementals_queued"
                ] += 1

    with session_factory() as db:
        stats = process_pending_vault_syncs(
            db,
            settings,
            batch_size=batch_size,
            max_pages_per_sync=max_pages_per_sync,
            http_client_factory=http_client_factory,
            now=current_time,
        )
    counters.update(
        {
            "syncs_claimed": int(stats.get("claimed", 0)),
            "syncs_completed": int(stats.get("completed", 0)),
            "syncs_rate_limited": int(stats.get("rate_limited", 0)),
            "syncs_requeued": int(stats.get("queued", 0)),
            "syncs_failed": int(stats.get("failed", 0)),
        }
    )
    store = build_object_store(object_store_config(settings))
    with session_factory() as db:
        counters["enrichment_jobs_queued"] = enqueue_library_enrichment(
            db, batch_size=batch_size, now=current_time
        )
    with session_factory() as db:
        enrichment_stats = process_pending_ingest_jobs(
            db,
            store,
            settings,
            batch_size=batch_size,
            http_client_factory=http_client_factory,
            now=current_time,
        )
    for key in ("claimed", "succeeded", "ignored", "failed", "deferred"):
        counters[f"ingest_jobs_{key}"] = int(enrichment_stats.get(key, 0))
    # Last, so a store outage cannot hold back the sync and enrichment steps above.
    backfill = backfill_reuse_verifications(
        session_factory,
        store,
        batch_size=settings.reuse_backfill_batch_size,
        budget_s=settings.reuse_backfill_budget_s,
        now=current_time,
    )
    counters["reuse_backfill_verified"] = backfill["verified"]
    counters["reuse_backfill_failed"] = backfill["failed"]
    return counters


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
