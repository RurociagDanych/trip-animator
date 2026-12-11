"""Draining a queued Vault sync: discovery and step execution."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from trip_api.config import Settings
from trip_api.db import (
    OAuthConnection,
    VaultActivity,
    VaultGear,
    VaultSyncState,
)
from trip_api.deps import ensure_utc
from trip_api.security import (
    SsrfBlockedError,
)
from trip_api.vault.enrichment import upsert_strava_activity_to_vault, upsert_strava_gears
from trip_api.vault.parsing import (
    _opt_int,
    _opt_str,
)
from trip_api.vault.strava_client import (
    _apply_rate_limit_info,
    _default_http_client,
    _get_valid_access_token_unlocked,
    _strava_vault_request,
    compute_rate_limit_pause,
)
from trip_api.vault.tiles import recompute_user_chronological_new_tiles
from trip_api.vault.types import (
    VAULT_SYNC_LEASE_SECONDS,
    VAULT_SYNC_MAX_RETRIES,
    VAULT_SYNC_PAGE_SIZE,
    VaultSyncTransientError,
)

logger = logging.getLogger(__name__)


def _extract_estimated_total(stats_payload: Mapping[str, Any]) -> int | None:
    total = 0
    found = False
    for section_key in ("all_ride_totals", "all_run_totals", "all_swim_totals"):
        section = stats_payload.get(section_key)
        if isinstance(section, Mapping):
            count_val = _opt_int(section.get("count"))
            if count_val is not None and count_val >= 0:
                total += count_val
                found = True
    if found and total > 0:
        return total
    return None


def _run_strava_discovery(
    *,
    db: Session,
    settings: Settings,
    state: VaultSyncState,
    conn: OAuthConnection,
    access_token: str,
    client_factory: Callable[[], httpx.Client],
    now: datetime,
) -> bool:
    auth_headers = {"Authorization": f"Bearer {access_token}"}
    now_utc = ensure_utc(now)

    state.status = "running"
    state.phase = "discovering_pages"
    state.lease_expires_at = now_utc + timedelta(seconds=VAULT_SYNC_LEASE_SECONDS)
    db.commit()

    athlete_resp = _strava_vault_request(
        client_factory,
        settings,
        "GET",
        "/api/v3/athlete",
        headers=auth_headers,
    )
    should_pause, next_retry, rl = compute_rate_limit_pause(
        athlete_resp.headers, athlete_resp.status_code, now_utc
    )
    _apply_rate_limit_info(state, rl)
    if athlete_resp.status_code == 200:
        athlete_json = athlete_resp.json()
        if isinstance(athlete_json, dict):
            upsert_strava_gears(
                db, user_id=state.user_id, athlete_payload=athlete_json, now=now_utc
            )
    if athlete_resp.status_code == 429 or should_pause:
        state.status = "rate_limited"
        state.phase = "rate_limit_paused"
        state.next_retry_at = next_retry
        state.lease_expires_at = None
        if athlete_resp.status_code == 429:
            state.last_error = "Strava rate limit (429) during discovery"
        db.commit()
        return False
    db.commit()

    if conn.external_athlete_id and state.mode == "full_backfill":
        stats_resp = _strava_vault_request(
            client_factory,
            settings,
            "GET",
            f"/api/v3/athletes/{conn.external_athlete_id}/stats",
            headers=auth_headers,
        )
        should_pause, next_retry, rl = compute_rate_limit_pause(
            stats_resp.headers, stats_resp.status_code, now_utc
        )
        _apply_rate_limit_info(state, rl)
        if stats_resp.status_code == 200:
            stats_json = stats_resp.json()
            if isinstance(stats_json, dict):
                est = _extract_estimated_total(stats_json)
                if est is not None:
                    state.estimated_total_activities = est
        if stats_resp.status_code == 429 or should_pause:
            state.status = "rate_limited"
            state.phase = "rate_limit_paused"
            state.next_retry_at = next_retry
            state.lease_expires_at = None
            if stats_resp.status_code == 429:
                state.last_error = "Strava rate limit (429) during discovery"
            db.commit()
            return False

    state.phase = "importing_activities"
    state.lease_expires_at = now_utc + timedelta(seconds=VAULT_SYNC_LEASE_SECONDS)
    db.commit()
    return True


def run_vault_sync_steps(
    db: Session,
    settings: Settings,
    state: VaultSyncState,
    conn: OAuthConnection,
    *,
    http_client_factory: Callable[[], httpx.Client] | None = None,
    max_pages: int | None = None,
    now: datetime | None = None,
    propagate_ssrf: bool = False,
) -> VaultSyncState:
    """Execute discovery + paginated resumable Strava sync commits with zero locks across HTTP."""
    client_factory = http_client_factory or _default_http_client
    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)

    try:
        access_token = _get_valid_access_token_unlocked(
            db=db,
            conn=conn,
            settings=settings,
            client_factory=client_factory,
            now=current_time,
        )

        if (
            state.mode == "full_backfill"
            and state.current_page == 0
            and state.phase
            in {
                "idle",
                "discovering_pages",
                "rate_limit_paused",
            }
        ):
            proceed = _run_strava_discovery(
                db=db,
                settings=settings,
                state=state,
                conn=conn,
                access_token=access_token,
                client_factory=client_factory,
                now=current_time,
            )
            if not proceed:
                return state

        auth_headers = {"Authorization": f"Bearer {access_token}"}
        pages_fetched = 0
        fetched_athlete_gears = False

        while max_pages is None or pages_fetched < max_pages:
            state.status = "running"
            state.phase = "importing_activities"
            state.lease_expires_at = current_time + timedelta(seconds=VAULT_SYNC_LEASE_SECONDS)
            db.commit()

            params: dict[str, int] = {"per_page": VAULT_SYNC_PAGE_SIZE}
            if state.backfill_cursor_before_epoch is not None:
                params["before"] = int(state.backfill_cursor_before_epoch)
            if state.incremental_after_epoch is not None:
                params["after"] = int(state.incremental_after_epoch)

            resp = _strava_vault_request(
                client_factory,
                settings,
                "GET",
                "/api/v3/athlete/activities",
                params=params,
                headers=auth_headers,
            )

            should_pause, next_retry, rl = compute_rate_limit_pause(
                resp.headers, resp.status_code, current_time
            )

            if resp.status_code == 429:
                _apply_rate_limit_info(state, rl)
                state.status = "rate_limited"
                state.phase = "rate_limit_paused"
                state.next_retry_at = next_retry
                state.lease_expires_at = None
                state.last_error = "Strava rate limit (429); paused until quota reset"
                db.commit()
                return state

            if resp.status_code != 200:
                _apply_rate_limit_info(state, rl)
                state.status = "failed"
                state.phase = "failed"
                state.last_failed_at = current_time
                state.lease_expires_at = None
                state.last_error = f"Strava activities fetch failed (status={resp.status_code})"
                db.commit()
                return state

            items = resp.json()
            if not isinstance(items, list):
                _apply_rate_limit_info(state, rl)
                state.status = "failed"
                state.phase = "failed"
                state.last_failed_at = current_time
                state.lease_expires_at = None
                state.last_error = "Malformed Strava activities response payload"
                db.commit()
                return state

            gear_rows = list(
                db.scalars(
                    select(VaultGear).where(
                        VaultGear.user_id == state.user_id,
                        VaultGear.provider == "strava",
                    )
                ).all()
            )
            gear_names = {g.gear_id: g.name for g in gear_rows}

            if state.mode == "incremental" and not fetched_athlete_gears and not should_pause:
                unknown_gear_ids = {
                    gear_id
                    for raw_item in items
                    if isinstance(raw_item, dict)
                    and (gear_id := _opt_str(raw_item.get("gear_id"), 64)) is not None
                    and gear_id not in gear_names
                    and not (
                        isinstance(raw_item.get("gear"), Mapping)
                        and _opt_str(raw_item["gear"].get("name"), 160) is not None
                    )
                }
                if unknown_gear_ids:
                    # End the read-only implicit transaction before HTTP I/O.
                    db.rollback()
                    athlete_resp = _strava_vault_request(
                        client_factory,
                        settings,
                        "GET",
                        "/api/v3/athlete",
                        headers=auth_headers,
                    )
                    fetched_athlete_gears = True
                    gear_pause, gear_next_retry, gear_rl = compute_rate_limit_pause(
                        athlete_resp.headers, athlete_resp.status_code, current_time
                    )
                    _apply_rate_limit_info(state, rl)
                    _apply_rate_limit_info(state, gear_rl)
                    if athlete_resp.status_code == 200:
                        try:
                            athlete_json = athlete_resp.json()
                        except ValueError:
                            athlete_json = None
                        if isinstance(athlete_json, dict):
                            gear_names = upsert_strava_gears(
                                db,
                                user_id=state.user_id,
                                athlete_payload=athlete_json,
                                now=current_time,
                            )
                    if athlete_resp.status_code == 429 or gear_pause:
                        should_pause = True
                        if gear_next_retry is not None and (
                            next_retry is None or gear_next_retry > next_retry
                        ):
                            next_retry = gear_next_retry
                else:
                    _apply_rate_limit_info(state, rl)
            else:
                _apply_rate_limit_info(state, rl)

            page_ext_ids: list[str] = []
            for raw_item in items:
                if isinstance(raw_item, dict):
                    raw_id = raw_item.get("id")
                    if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0:
                        page_ext_ids.append(str(raw_id))

            existing_map: dict[str, VaultActivity] = {}
            if page_ext_ids:
                existing_rows = list(
                    db.scalars(
                        select(VaultActivity).where(
                            VaultActivity.user_id == state.user_id,
                            VaultActivity.source_provider == "strava",
                            VaultActivity.external_activity_id.in_(page_ext_ids),
                        )
                    ).all()
                )
                existing_map = {row.external_activity_id: row for row in existing_rows}

            page_min_epoch: int | None = None
            for raw_item in items:
                state.total_scanned += 1
                if not isinstance(raw_item, dict):
                    state.total_failed += 1
                    continue
                try:
                    upsert_res = upsert_strava_activity_to_vault(
                        db,
                        user_id=state.user_id,
                        item=raw_item,
                        now=current_time,
                        gear_names_by_id=gear_names,
                        existing_by_ext_id=existing_map,
                    )
                    existing_map[upsert_res.vault_activity.external_activity_id] = (
                        upsert_res.vault_activity
                    )
                    item_epoch = int(ensure_utc(upsert_res.vault_activity.started_at).timestamp())
                    if page_min_epoch is None or item_epoch < page_min_epoch:
                        page_min_epoch = item_epoch

                    if upsert_res.created:
                        state.total_upserted += 1
                    else:
                        state.total_skipped_existing += 1
                    if not upsert_res.has_gps:
                        state.total_skipped_no_gps += 1
                    if upsert_res.tiles_computed:
                        state.tiles_computed_count += 1
                except Exception as exc:
                    logger.warning("Skipping malformed Strava activity in Vault sync: %s", exc)
                    state.total_failed += 1

            pages_fetched += 1
            state.current_page += 1
            state.vault_version = int(state.vault_version or 1) + 1
            state.last_synced_at = current_time

            if page_min_epoch is not None:
                prev_cursor = state.backfill_cursor_before_epoch
                next_cursor = page_min_epoch - 1
                if prev_cursor is not None and next_cursor >= prev_cursor:
                    next_cursor = prev_cursor - 1
                state.backfill_cursor_before_epoch = max(0, next_cursor)

            reached_end = len(items) < VAULT_SYNC_PAGE_SIZE or len(items) == 0
            if (
                not reached_end
                and state.incremental_after_epoch is not None
                and page_min_epoch is not None
                and page_min_epoch <= state.incremental_after_epoch
            ):
                reached_end = True
            if not reached_end and state.backfill_cursor_before_epoch == 0:
                reached_end = True

            db.commit()

            if reached_end:
                state.phase = "computing_tiles"
                state.lease_expires_at = current_time + timedelta(seconds=VAULT_SYNC_LEASE_SECONDS)
                db.commit()

                recompute_user_chronological_new_tiles(db, state.user_id)

                latest_started = db.scalar(
                    select(func.max(VaultActivity.started_at)).where(
                        VaultActivity.user_id == state.user_id,
                        VaultActivity.source_provider == "strava",
                    )
                )
                bounds = [
                    int(ensure_utc(latest_started).timestamp()) if latest_started else None,
                    state.backfill_upper_epoch if state.mode == "full_backfill" else None,
                ]
                present = [b for b in bounds if b is not None]
                state.incremental_after_epoch = min(present) if present else None

                state.status = "completed"
                state.phase = "completed"
                state.last_synced_at = current_time
                state.last_completed_at = current_time
                state.last_failed_at = None
                state.last_error = None
                state.next_retry_at = None
                state.lease_expires_at = None
                state.vault_version = int(state.vault_version or 1) + 1
                if state.mode == "full_backfill":
                    state.backfill_completed_at = current_time
                    state.backfill_cursor_before_epoch = None
                db.commit()
                return state

            if should_pause:
                state.status = "rate_limited"
                state.phase = "rate_limit_paused"
                state.next_retry_at = next_retry
                state.lease_expires_at = None
                db.commit()
                return state

        # Inline page cap reached with more pages still remaining: hand off to background worker.
        state.status = "queued"
        state.phase = "importing_activities"
        state.lease_expires_at = None
        db.commit()
        return state
    except Exception as exc:
        db.rollback()
        refreshed = db.get(VaultSyncState, state.id)
        if refreshed is not None:
            if (
                isinstance(exc, VaultSyncTransientError)
                and refreshed.retry_count < VAULT_SYNC_MAX_RETRIES
            ):
                refreshed.retry_count += 1
                refreshed.status = "queued"
                refreshed.next_retry_at = current_time + timedelta(
                    seconds=min(60 * 2 ** (refreshed.retry_count - 1), 900)
                )
            else:
                refreshed.status = "failed"
                refreshed.phase = "failed"
                refreshed.last_failed_at = current_time
                refreshed.next_retry_at = None
            refreshed.lease_expires_at = None
            refreshed.last_error = f"{type(exc).__name__}: {exc}"[:500]
            db.commit()
            if propagate_ssrf and isinstance(exc, SsrfBlockedError):
                raise
            return refreshed
        raise
