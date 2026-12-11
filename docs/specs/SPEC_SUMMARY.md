# Spec summary

> Purpose: Keep the settled decisions of every feature area in one short file, after the detailed specs are folded in.
> Audience: contributors, reviewers
> Last reviewed: 2026-12-08

Sections:

- How this file is maintained
- Activity Library
- Activity Weather
- Cinematic Photos
- Gold rebuild after Silver changes
- Marked Trails
- Observability
- Public Launch and Credits
- Remote Render Backend
- Shared Object Store
- Summit Names
- Terrain Relief Overlays

## How this file is maintained

- A detailed spec may live in `docs/specs/` only while its feature is being built. It is temporary working material.
- The PR that completes the feature folds the spec into one section of this file (a few bullets) and deletes the original.
- Decisions settled while grilling a plan go directly into this file. There are no ADR files and no `docs/decisions/` directory.
- A section for a decision recorded before its feature exists starts with `Status: planned`. The PR that ships the feature updates the status and checks the bullets against the code.
- A changed decision is edited in place with a short dated "Revised YYYY-MM-DD" bullet that keeps the reason.

## Activity Library

Status: partly shipped. The catalog, saved views, hide and disconnect lifecycle and "create project from library" exist (`routers/vault.py`, `library_views.py`, `library_lifecycle.py`, `library_projects.py`). Exploration tiles, trends and records are not built; only the separate Atlas H3 heatmap exists.

- The library is a private per-user catalog of all sporting history, separate from Atlas (curated trips). Bulk historical import lives only in the library area.
- Library activities are independent of projects. Importing never creates trips, and one activity can feed many projects without duplicating its identity.
- A split of a stage in a project is project-local: it must not change the canonical activity, its totals or coverage. A source refresh never overwrites project-local cuts.
- Ingestion is two-stage (metadata searchable first, tracks enriched later) with durable server-side job state, so closing the browser never loses work. A bounded page or rate-limit wait is never reported as complete history.
- Search, list, map and statistics share one server-side selection. Unknown measurements stay unknown, not zero; activities without GPS stay in summaries.
- Hiding is reversible. Permanent deletion needs an impact preview and must prevent silent re-import. Neither touches the provider's activity.
- Reuse readiness is a persistent advisory verification stored on `vault_activities`: `reuse_verified_fingerprint` (sha256 of the source identity, without `updated_at`) and an informational `reuse_verified_at`. It counts while the fingerprint matches and the activity has GPS and is connected; it never expires. Artifact writers set it in the same transaction, after the bytes were stored and hashed (webhook and library enrichment ingest); clearing the artifacts clears it, and a changed key or hash invalidates it by itself. The minute Airflow DAG `trip_strava_incremental_sync` backfills older rows in bounded batches (`REUSE_BACKFILL_BATCH_SIZE`, `REUSE_BACKFILL_BUDGET_S`) and records failures in `reuse_verify_failed_at`, skipping them for an hour. A stale (non-matching) fingerprint is re-verified like a missing one; a result is written only while the row still has the checked keys and hash; a row-specific error fails that row, while object store errors end the batch. The S3 client defaults to 5 s connect and 30 s read timeouts with 3 attempts, and the DAG task has a five-minute execution timeout. The list and detail endpoints report `ready` from these columns without object store reads. Project creation and append still verify the original artifacts, so readiness never authorizes a copy.
- `POST /vault/activities/reuse-status` is the fallback for rows without a stored verification. It ends its database transaction before any object store read, verifies serially within `REUSE_STATUS_BUDGET_S` (5 s) and reports unchecked activities as `waiting`; outcomes are stored in a short separate transaction. On PostgreSQL a per-user advisory lock allows one verifying request at a time; a concurrent request returns stored statuses with the rest as `waiting` and does no object reads. Items never found unavailable go first. The library polls one batch at a time, drops resolved ids from later polls, and polls the sync status every 10 s.
- Accepted risk: the Strava API policy limits persistent storage of API-derived data. The owner deferred this until a broader release; check it before any release beyond personal use.

### Strava sync budget

Status: shipped. Conserves Strava API quota; the 30-minute polling cost an idle user at least 96 calls a day, now about 1.

- The minute DAG `trip_strava_incremental_sync` stays as the queue worker (manual, login and daily syncs, backfill, rate-limit resumes, webhooks, track enrichment). Only automatic discovery changed.
- Daily Sync: an incremental sync is queued once the last completed sync (`last_completed_at`) is 24 hours old (rolling, `STRAVA_DAILY_SYNC_INTERVAL_S`); any completed sync resets the clock, which staggers users. Rejected: one fixed UTC cron for everyone (burst against the 15-minute Strava limit).
- A failed incremental sync is retried by Daily Sync 24 hours after the failure (`last_failed_at`); a failed incomplete Historical Import still needs a manual retry.
- Login Sync: password, Google and dev sign-in queue a best-effort sync that never fails or blocks sign-in (it skips instead of waiting on a busy sync row, at most a short lock timeout, or when the row is active). It waits 15 minutes after the last completion or failure (`STRAVA_LOGIN_SYNC_COOLDOWN_S`), and starts a Historical Import for users without history. Not on `/auth/me`: 7-day sessions would turn page loads into polling. Free of the manual budget.
- Manual Sync Budget: `POST /api/v1/vault/sync/strava` allows 3 enqueues per rolling 60 minutes per user (`STRAVA_MANUAL_SYNC_LIMIT`, `STRAVA_MANUAL_SYNC_WINDOW_S`), charged only when a sync is actually queued, stored in `vault_manual_sync_charges` under a per-user lock. Exhausted requests get `429` with `Retry-After`; the status response carries `manual_sync_limit`, `manual_sync_remaining`, `manual_sync_reset_at`, and the library disables the button. Rejected: the fixed-window `rate_limits` table (boundary bursts) and counting `AuditEvent` rows.
- A completed row without `backfill_completed_at` (old incremental-only runs) is promoted once to a Historical Import by Daily and Login Sync; a completed row with a missing `last_completed_at` uses `last_synced_at`, then `updated_at`, as its clock.
- Once history is complete, a manual `full` or `full_backfill` request gets `409` and is not charged: incremental sync and webhooks keep it current, and a full re-scan would spend many calls for one budget slot. The web UI only sends `incremental`. A manual retry of a failed Historical Import is charged and resumes from `backfill_cursor_before_epoch`.
- A backfill hands over to incremental at its own upper bound (`backfill_upper_epoch`), so a newer webhook activity does not leave a gap.
- The sync endpoint keeps a separate abuse guard of 10 requests per minute per user; it does not change budget semantics.
- Incremental runs keep the `start_date` cursor with a 1-hour overlap (Strava filters `after` by start time, so `last_synced_at` would miss late uploads); a sync triggered before any history exists becomes a Historical Import.
- Incremental runs skip `GET /api/v3/athlete` unless an activity has an unknown `gear_id`, so gear renames refresh only on full backfill.
- Webhook ingestion and one-time track enrichment are outside the budget. Legacy editor picker endpoints are unchanged.

## Activity Weather

Status: shipped.

- Weather is fetched on demand per project by a durable Weather Sync job, never as a library-wide backfill or a scheduled sync. Selecting a weather metric starts the sync; there is no fetch button.
- Provider: Visual Crossing Timeline API behind a provider interface (commercial use allowed). The key is `VISUAL_CROSSING_API_KEY`; without it the weather metrics are disabled. Free Open-Meteo, ERA5 and station datasets were rejected for licence, speed or coverage.
- The shared cache has no user data and is keyed by a 0.25 degree cell and UTC hour. Revised 2026-11-29: one request fetches one cell and one UTC day (bills 24 records), because the single-hour request returned values 5 to 8 degrees Celsius below the hourly timeline at midday.
- Hours that have not ended are forecasts and are never cached. A stage spans at most 14 days of weather.
- Weather is pinned into a Server Render job at enqueue time (the render never calls the provider), capped at 5000 samples. Enqueue is rejected while a sync is running.
- Attribution to Visual Crossing is shown in the editor, on the share page and as a caption under the panel in films.
- A film can carry up to two Statistics Panels; old single-panel specs are upgraded on load without a migration.

## Cinematic Photos

Status: shipped (`cinematic_stop` photo card style, 100 photos per project).

- A trip holds at most 100 photos (`MAX_PHOTOS_PER_PROJECT`), enforced under the project lock.
- The marker stops at a photo, the map zooms in, and the full photo fills the frame while route progress is frozen. Stops add time to the film instead of shortening travel.
- Photos close in marker travel time form one group with one zoom-in; the gap is `photo_group_gap_seconds` (default 1.0, range 0 to 180), compared with the preceding photo in route order.
- The base duration setting excludes photo holds. The film length is not capped by the 180 second duration limit and nothing is truncated silently; the worker probes the real frame count before chunking.
- A preview shortens only the journey, so preview and export group the same photos.

## Gold rebuild after Silver changes

Status: shipped.

- Gold is rebuilt per user when that user's Gold Input Fingerprint changes, not when a writer says so. One mechanism covers every stage Silver writer in the API and in Airflow, present and future, without Airflow credentials in the API.
- The fingerprint covers `(project_id, stage_id, silver_object_key)` of every stage with Silver, plus `gold_schema_version`, so a schema bump rebuilds every user. It is read after the build lock is taken and before the build reads its Silver references, so a write during a build leaves a mismatch and costs one follow-up build, never a missed change.
- Invariant: stage Silver objects are immutable. A content change (trim, split, replay) writes a new key and a new stage gets a new id, so the key is enough and no content column is needed. The 24 h staleness rule is the net for a future writer that breaks the invariant.
- `trip_dbt_gold_pipeline` runs every minute with `max_active_runs=2` (a controller decision after a heavy review, so one slow build does not block follow-ups of other users): one planner task, then one build per planned user (two at a time across runs, `max_active_tis_per_dag=2`). A started build holds a lease of the 45 minute task timeout in `gold_build_state.next_attempt_at`, so a later run does not plan it while the lease runs. A mapped task that waited for a slot re-reads the state row under the advisory lock and skips with `not_due` or `up_to_date` when another run already built or failed the user. A run plans at most 4 users, changed users first, then at most 2 users whose last build is older than 24 h. There is no quiet period, so a bulk import that commits stages over several minutes can cause one incremental build per minute for that user.
- Failures back off per user by `min(2^n, 60)` minutes, recorded when an attempt starts so a killed build counts as failed. A Silver change during backoff does not bypass it.
- A user left with no stage Silver has their Gold removed within about a minute, and the state row too unless the user still has a fingerprint (only blank Silver keys), in which case the row is kept marked as built. The legacy shared Gold file is removed once every user with Silver has a completed build (a partial build counts), and the planner checks for it with one S3 HEAD every minute afterwards.
- Only stage Silver counts. A Strava import that only adds Vault (Library) activities changes no Gold input and triggers no build.
- The owner asked for Gold rebuilds right after new Silver. The change-detection mechanism (a fingerprint instead of an Asset or an explicit trigger), the 24 h per-user staleness rule in place of the hourly safety net, and the decoupling of overlapping DAG runs are controller decisions taken after a heavy review, not owner decisions.

## Marked Trails

Status: partly shipped. Hiking, cycling and MTB overlays, the build CLI, the Airflow DAG `trip_marked_trails_build` and render pinning are in the code. The S3, CloudFront and Fargate Terraform is in the repo; whether it is applied is not verifiable from the code.

- Trip Animator builds its own Europe-wide PMTiles from OpenStreetMap route relations instead of using a hosted tile provider. Free servers forbid bulk fetching (an MP4 export fetches every tile), keyed providers charge per tile and expose keys, and raster tiles blur in 4K.
- The overlay is per project (`marked_trail_types`, empty means off) and sits under the route on every map style. Tiles stop at z13 and MapLibre overzooms above it.
- The build is an operator-triggered DAG: no schedule, `max_active_runs=1`, its own one-slot pool. The CLI refuses to start with less than 24 GiB free (`MARKED_TRAILS_MIN_FREE_BYTES`). The Europe extract is processed one country at a time because it does not fit on the VPS.
- Revised 2026-11-28: the first full Europe build on the VPS was disk-bound (15% of the ways after 2 h 38 min), so an optional ECS Fargate backend (`MARKED_TRAILS_BUILD_BACKEND=fargate`) was added. The VPS stays the default and the rollback path.
- Publication: one immutable prefix per build plus a `current.json` pointer. A build replaces the pointer only if it is at most 1 GiB and its size and counts are within 20% of the previous build. At most two builds are kept. A render pins the build id at enqueue and falls back to the current build when the pinned one is gone.
- Hosting: builds live in a private S3 bucket in us-east-1 behind CloudFront, read by the editor and by the render Lambdas, because Lambda cannot reach a path on the VPS and S3 keeps tile traffic off the VPS. Serving through Caddy or the RustFS bucket was rejected.
- Without `MARKED_TRAILS_BASE_URL` or a usable build the toggles are disabled and renders still succeed. Russia and areas outside the Geofabrik `europe` children are not covered.

## Observability

Status: shipped as an optional stack, off by default (`OBSERVABILITY_ENABLED=false`).

- Grafana, Loki, Alloy and Prometheus run on the same VPS in Docker Compose. Grafana is operator-only behind an SSH tunnel; everything else is private.
- The application must keep working when monitoring is down. Missing or stale signals show as unknown, never as zero or healthy.
- No alert rules and no notifications. Dashboards, checks and logs are viewed on demand.
- Retention is 7 days of logs (`168h`) and 15 days of metrics. Observability history is not backed up.
- An optional synthetic editor-startup check runs in Chromium (`infra/observability/editor-probe.py`). `/metrics` is answered with 403 at Caddy; `METRICS_TOKEN` must be set before `apply-observability.sh` enables the stack.
- Alloy reads container logs over a read-only Docker socket mounted only on the `alloy` container, and promotes only low-cardinality labels. Per-job fields stay in the JSON body.
- One flag in `.env` controls it, applied through `infra/scripts/apply-observability.sh`; disabling stops only monitoring and keeps its data.

## Public Launch and Credits

Status: shipped.

- Registration is open (`REGISTRATION_ENABLED`, default true) with mandatory email verification, uniform anti-enumeration responses, async SMTP and optional Cloudflare Turnstile. Google OIDC sign-in is optional and links to an existing account only when both emails are verified. Public `/privacy` and `/terms` pages exist (`router.tsx`).
- Users can delete their own account (`DELETE /api/v1/auth/me`), which also purges their stored objects.
- Local Export stays free and unlimited. Server Render is paid in Render Credits, granted through operator vouchers (`trip-api` CLI) into an append-only ledger. There is no payment gateway and no admin UI.
- Price is proportional to pixel-frames: 1920x1080 at 30 fps for 60 s of film costs 100 credits, with a minimum of 10 and a 1.5 factor for 3D terrain. Failures refund idempotently; a cache hit costs 0; an insufficient balance returns 402.
- Quotas: `MAX_PROJECTS_PER_USER=25`, `MAX_STAGES_PER_PROJECT=30`, `MAX_ACTIVE_RENDERS_PER_USER=1`. Server Render caps: `SERVER_RENDER_MAX_DURATION_S=120.0`, `SERVER_RENDER_MAX_FPS_LOCAL=30`, `SERVER_RENDER_MAX_FPS_REMOTE=60`.
- `RENDER_REMOTE_MAX_INFLIGHT=3` bounds concurrent remote renders; pair it with `reserved_concurrent_executions = 24` in the standalone Terraform root.

## Remote Render Backend

Status: shipped (`RENDER_BACKEND=local` by default, `aws_sfn_lambda` optional).

- Rendering goes through a narrow `RenderBackend` protocol so another backend can be added without touching the editor or renderer. The local worker ignores jobs of other backends.
- The AWS backend uses classic Lambda containers (no VPC, no NAT) with Step Functions: up to 300 frames render in one Lambda, longer films fan out in 200 frame chunks (15 preroll frames, Map concurrency 8) and join with `ffmpeg -c copy`. GPU backends were left out because of idle cost and cold starts.
- The API hands work over through a transactional outbox (`FOR UPDATE SKIP LOCKED`) and a reconcile loop; it never holds DB locks across S3 or AWS calls.
- Lambdas get a self-contained Render Bundle in a staging bucket with a 3-day expiry and never receive database or primary store credentials. Callbacks are optional and HMAC-signed; polling reconciliation works without them.
- Refund and cancel rules follow the credit ledger: cancel before dispatch refunds, after dispatch it stops the execution without a refund.

## Shared Object Store

Status: shipped (`packages/object-store`, import `trip_object_store`).

- One package owns the `ObjectStore` protocol, the local and S3 backends and the factory, replacing diverged copies in the API and the worker. Apps keep their settings and env var names (`OBJECT_STORE_BACKEND`, `LOCAL_OBJECT_STORE_DIR`, `S3_BUCKET` and the other `S3_*` names).
- The package reads no env vars, does not log and has no retry loop, so storage errors reach the worker's job-level requeue.
- Writes are atomic (last writer wins); both backends validate keys the same way; `delete` of a missing key is a no-op.
- The Marked Trails store and the Summit Names reads reuse it instead of adding another copy.

## Summit Names

Status: shipped (films, share page, build and dbt models; the built-in 70 pass list is removed).

- Films and the share page show the Summit Name from OpenStreetMap (`natural=peak`, `natural=saddle`, `mountain_pass=yes`, with a `name`) instead of the climb category. The editor keeps categories.
- A Climb without a name gets no map pin and no callout in the film; the share page still lists it with its elevation. Names use the local OSM `name` tag.
- Names ship in the Marked Trails build (`summit_names.parquet`, same build id), so coverage is Europe and a rebuild picks up new names. Online lookups (Overpass, Nominatim) were rejected because of usage policies and the runtime dependency. Cached climbs are recomputed when a newer build exists.
- Revised 2026-11-30: the owner measured 75 real climbs. True matches were 6 to 142 m from the track and false names 217 to 342 m, so the first rule (300 m, elevation within 100 m) was replaced.
- Rule in force: candidates within 500 m of the Climb Summit (`SUMMIT_NAME_CANDIDATE_RADIUS_M`); the track must pass within 150 m of the feature, measured over the Climb plus 1 km after its end (`SUMMIT_NAME_TRACK_RADIUS_M`, `SUMMIT_NAME_TRACK_TAIL_M`); a peak with an elevation tag must be within 30 m of the summit elevation (`SUMMIT_NAME_PEAK_ELEVATION_TOLERANCE_M`).
- The closest feature to the track wins; ties go to a pass, then a saddle, then a peak. The dbt vars carry the same values and a test keeps them equal to the Python constants.
- Pin labels are cut to 18 characters; the callout width is 136 to 200 px (`climb-names.ts`), estimated by one shared function.

## Terrain Relief Overlays

Status: shipped for Contour Lines and Hillshade. The 3D terrain overhaul (pitch caps, 3D hillshade, route draping) is not built.

- Contour Lines and Hillshade are two independent boolean render spec fields (`show_contour_lines`, `show_hillshade`) that work on every map style in 2D and 3D.
- Both use the public Mapzen Terrarium tiles. Contours are generated in the browser or renderer with `maplibre-contour`, so there is no S3 storage and no build pipeline.
- Legacy `topo-relief` projects that omit `show_hillshade` load with Hillshade on; the user can still turn it off.
- Layers sit below roads, Marked Trails and the route. Colours adapt to light and dark styles. The toggles have no density, colour or unit controls, and labels are metric.
- Server renders fetch Terrarium tiles through the anti-SSRF proxy; if the tiles are unreachable the film renders without the overlay instead of failing. "Elevation: Mapzen Terrain Tiles" attribution is emitted once whenever any DEM-backed feature is active.
