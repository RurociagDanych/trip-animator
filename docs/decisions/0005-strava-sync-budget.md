# 0005 Strava sync budget: daily automatic sync, login sync, and manual quota

> Purpose: Record how Strava Activity Library synchronization is scheduled, triggered, and rate-limited to stay within Strava API quotas.
> Audience: contributors, reviewers
> Last reviewed: 2026-12-08

Sections:

- Context
- Decision
- Considered options
- Consequences

## Context

The Airflow DAG `trip_strava_incremental_sync` runs every minute (`* * * * *`) to both drain queued Vault sync and ingest work and enqueue periodic incremental syncs for every active Strava connection every 30 minutes (`INCREMENTAL_INTERVAL`). Because each incremental run unconditionally fetches `/api/v3/athlete` before `/api/v3/athlete/activities`, an idle connected user spends at least 96 Strava API calls per day polling empty results. Meanwhile, `POST /api/v1/vault/sync/strava` enforces a hardcoded 10-per-minute fixed-window limit before checking whether Strava is connected or a sync is already active, and signing in does not trigger a sync.

Strava's API rate limits are tight per application (short 15-minute and daily read limits), and `GET /api/v3/athlete/activities?after=<epoch>` filters by activity `start_date`, not by upload time. At the same time, the minute Airflow DAG cannot be slowed down to once per day because it is the sole worker draining queued manual syncs, multi-page historical backfills, rate-limit retries, real-time Strava webhook `IngestJob`s, and one-time `library_enrichment` stream fetches.

## Decision

- **Keep the minute Airflow DAG as the queue worker; change automatic discovery to Daily Sync.** `trip_strava_incremental_sync` continues to run every minute (`* * * * *`, preserving its DAG ID) so manual syncs, login syncs, historical backfills, rate-limit resumes, webhooks, and stream enrichment stay responsive. Automatic incremental discovery changes from 30 minutes to a configurable rolling 24-hour interval (default 24 hours) measured from the user's last successful sync completion (`last_completed_at`). Any completed sync—Daily Sync, Login Sync, or manual sync—resets the 24-hour clock, naturally staggering users across the day.
- **Add best-effort Login Sync on explicit sign-in.** Explicit authentication flows (`POST /api/v1/auth/login`, `POST /api/v1/auth/google/callback`, and `POST /api/v1/auth/dev-login`)—never `GET /api/v1/auth/me` session checks—enqueue a Strava sync in the database as a best-effort side effect that never blocks or fails authentication. Login Sync does not consume the Manual Sync Budget, is a no-op when a sync is already `queued`, `running`, or `rate_limited`, and enforces a 15-minute cooldown from `last_completed_at` so repeated or multi-device logins cannot churn Strava quota.
- **Keep overlap-safe incremental cursors and safe initial-backfill promotion.** All incremental syncs (Daily Sync, Login Sync, and manual sync) continue to query Strava with `after = max(0, incremental_after_epoch - 3600)` (one hour before `MAX(VaultActivity.started_at)`), falling back to `last_completed_at - 3600` when `backfill_completed_at` is set and the user has zero Strava activities. Because Strava filters `after` by activity `start_date`, this avoids missing rides that started before the prior sync and uploaded later while still finishing in one API page when nothing is new. If a Login Sync or manual sync triggers when `VaultSyncState` does not yet exist (`state is None`), it enqueues `full_backfill` instead of `incremental` so the initial Historical Import is never bypassed.
- **Track completion and failure timestamps separately from per-page progress.** `VaultSyncState` gains a dedicated completion timestamp (`last_completed_at`) for the 24-hour Daily Sync clock and the 15-minute Login Sync cooldown, leaving per-page `last_synced_at` updates intact. A failed incremental sync (`backfill_completed_at is not None` and `status == "failed"`) no longer blocks automatic sync indefinitely: it becomes eligible for Daily Sync again 24 hours after the failed attempt (tracked with a dedicated failure timestamp rather than `updated_at`, which moves on `vault_version` bumps). A failed incomplete backfill (`backfill_completed_at is None` and `status == "failed"`) keeps current behavior: neither Daily Sync nor Login Sync auto-retries it; the user retries manually.
- **Enforce a rolling Manual Sync Budget of 3 per hour per user.** `POST /api/v1/vault/sync/strava` enforces a configurable rolling 60-minute sliding window (default 3 syncs per 3600 seconds) across all request modes (`incremental`, `full`, `full_backfill`). A charge is recorded only when a new sync is actually enqueued—never on 400 (not connected), 422 (invalid parameters), or an idempotent no-op while a sync is already `queued`, `running`, or `rate_limited`. Charges live in a dedicated PostgreSQL table (`user_id`, `created_at`, composite index on `(user_id, created_at)`) managed via Alembic migration—not derived from `AuditEvent`. Counting and inserting run under a per-user transaction lock (`SELECT ... FOR UPDATE` on the user's `VaultSyncState` row, or a transaction advisory lock keyed by user ID when no state row exists) so concurrent requests cannot exceed the limit; rows older than the window are pruned opportunistically on insert. Legacy Editor `StravaPickerModal` endpoints (`/api/v1/strava/import-all`, `/api/v1/strava/activities`) remain out of scope and unchanged.
- **Skip unconditional `GET /api/v3/athlete` on incremental runs.** Incremental syncs skip the page-0 `/api/v3/athlete` discovery call unless an imported activity references a `gear_id` not yet present in `vault_gears`. `full_backfill` keeps the unconditional fetch. Idle incremental runs therefore cost 1 Strava API call instead of 2.
- **Surface Manual Sync Budget in sync status and the Activity Library UI.** `VaultSyncStatusOut` (`GET /api/v1/vault/sync/status` and `POST /api/v1/vault/sync/strava`) adds `manual_sync_limit`, `manual_sync_remaining`, and `manual_sync_reset_at` (timestamp when the next slot frees up, or `null` when remaining > 0). Exhausted manual syncs return HTTP `429` with a descriptive detail message and `Retry-After` header. `ActivityLibraryView` disables the sync button while `status === "rate_limited"` or `manual_sync_remaining === 0` and displays remaining manual syncs and the next available time.
- **Keep webhooks and one-time `library_enrichment` outside the sync budget.** `POST /api/v1/strava/webhook` ingestion and one-time `library_enrichment` stream fetches continue to drain every minute in the Airflow DAG without being throttled by the daily/login/manual budget, while still honoring Strava upstream rate-limit pauses (`next_retry_at`).

## Considered options

- **Fixed daily UTC cron or separate daily Airflow DAG for automatic discovery**: rejected. Queueing all active users simultaneously at one UTC timestamp creates a synchronized burst against Strava's 15-minute rate limit and still polls users who just synced manually or at login.
- **Reuse the fixed-window `rate_limits` table for the manual sync limit**: rejected. Fixed windows allow boundary bursts (e.g., 3 syncs just before window expiry plus 3 immediately after) and make per-slot recovery less predictable for a user-facing 3-per-hour budget.
- **Derive the manual sync budget from `AuditEvent`**: rejected. `AuditEvent` is an operational audit log whose retention, semantics, and indexing are decoupled from transactional quota enforcement.
- **Use `last_synced_at` directly as Strava's `after` parameter on Login Sync**: rejected. Strava filters `after` by activity `start_date`, not upload time, so activities started before the previous sync and uploaded later would be missed.
- **Trigger Login Sync on `GET /api/v1/auth/me`**: rejected. Sessions persist for 7 days and `/auth/me` is called on every page reload; triggering syncs there turns normal navigation into background polling.
- **Keep unconditional `GET /api/v3/athlete` on every incremental sync**: rejected. It doubles the minimum Strava API cost of every idle sync solely to refresh gear metadata that rarely changes.

## Consequences

- Idle connected users drop from at least 96 Strava API calls per day (48 thirty-minute polls × 2 calls) to 1 call per day.
- Users with 7-day persistent cookies who never re-authenticate rely on webhooks (when configured), Daily Sync, and manual sync rather than Login Sync.
- Gear renames or distance updates on existing Strava gear are no longer refreshed on every incremental sync; new gear IDs still trigger a lazy fetch, and full backfills still refresh all gear.
- A new Alembic migration adds the manual sync charge table and the `VaultSyncState` completion/failure timestamp columns; account deletion must also clean up rows in the manual sync charge table.
- Existing `README.md` and `docs/OPERATIONS.md` descriptions of `trip_strava_incremental_sync` will be updated alongside the implementation in Phase 2.
