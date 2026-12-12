# Trip Animator — System Architecture

> Purpose: Describe the system containers, the Bronze/Silver/Gold telemetry pipeline, the local and AWS render pipelines, the observability stack and the configuration contract.
> Audience: contributors, reviewers
> Last reviewed: 2026-12-10

Sections:

- 1. System Context & Container Architecture
- 2. Medallion Telemetry Pipeline (`Bronze -> Silver -> Gold`)
- 3. Deterministic 1:1 WYSIWYG Render Pipeline
- 4. AWS Remote Render Path (Step Functions + Lambda)
- 5. Service & Container Topology (`infra/compose.yaml`)
- 6. Observability Stack (`infra/compose.observability.yaml`)
- 7. Configuration Contract (`.env.example`)

Trip Animator is a security-hardened, multi-day GPS & Strava trip animation platform pairing a **React 19 + MapLibre/Deck.gl** editor with a **Python 3.12 Medallion Data Platform** (`Polars` + `GeoParquet` + `DuckDB` + `dbt-duckdb`) and a **deterministic Playwright + FFmpeg** server-side video render pipeline.

---

## 1. System Context & Container Architecture

```mermaid
flowchart TB
    User["User Browser (React 19 SPA)"]

    subgraph Edge["Ingress Edge"]
        Caddy["Caddy 2 Edge Proxy (:80 / :443, TLS, CSP, HSTS, 25MB limit)"]
    end

    subgraph Frontend["Web Tier"]
        Web["Web Static Container (nginx-unprivileged :8080, SPA)"]
    end

    subgraph Backend["Application & Data Tier"]
        API["FastAPI Backend (:8000, Argon2id, CSRF, OAuth2 PKCE, Rate Limits)"]
        Subproc["Isolated GPX Parser Subprocess (defusedxml + 15s timeout)"]
        Polars["Polars ETL (Bronze -> Silver GeoParquet + Multi-LOD)"]
        DuckDB["DuckDB + Spatial + dbt-duckdb (Gold Marts + LTTB Charts)"]
    end

    subgraph State["Persistence & Object Storage"]
        PG["PostgreSQL 17 (OLTP Metadata, AEAD Tokens, SKIP LOCKED Queue)"]
        Store["ObjectStore (RustFS S3 / LocalObjectStore: Bronze, Silver, Gold, Outputs)"]
    end

    subgraph Jobs["Background Jobs"]
        Ingest["Ingest Worker (Strava webhook IngestJobs, Weather Sync, retention reaper)"]
        Airflow["Airflow 3 (Strava sync, per-user dbt Gold, maintenance, Marked Trails build)"]
    end

    subgraph RenderTier["Async Render Tier"]
        Worker["Render Worker (Playwright Chromium -> Fixed-Argv FFmpeg -> ffprobe)"]
    end

    subgraph AWS["Optional AWS Remote Render (RENDER_BACKEND=aws_sfn_lambda)"]
        SFN["Step Functions state machine"]
        Lambda["Render Lambda (container image of the worker)"]
        Staging["S3 staging bucket"]
    end

    subgraph External["Allowlisted External Services"]
        Strava["Strava API v3 (OAuth2 PKCE + Streams)"]
        Tiles["OpenFreeMap / Pinned Tile Origin"]
        Weather["Visual Crossing Timeline API"]
        Google["Google OIDC"]
        Turnstile["Cloudflare Turnstile"]
    end

    User -->|"HTTPS / Cookie + X-CSRF-Token"| Caddy
    Caddy -->|"/* -> static SPA"| Web
    Caddy -->|"/api/*, /health, /ready"| API

    API --> Subproc
    Subproc --> Polars
    Polars -->|"Silver GeoParquet + LOD"| Store
    API -->|"Bronze Raw GPX/JSON & Signed Outputs"| Store
    API -->|"SQLAlchemy 2.0 / psycopg"| PG
    API -->|"Query GeoParquet"| DuckDB
    DuckDB -->|"Read Silver / Write Gold"| Store
    API -->|"Allowlisted OAuth2 / Streams"| Strava
    API -->|"OIDC code exchange + JWKS"| Google
    API -->|"siteverify"| Turnstile

    Ingest -->|"SKIP LOCKED ingest_jobs / weather_sync_jobs"| PG
    Ingest -->|"Strava streams"| Strava
    Ingest -->|"Hourly weather"| Weather
    Ingest -->|"Silver / caches"| Store
    Airflow -->|"dbt-duckdb Gold build"| Store

    Worker -->|"Claim Job (FOR UPDATE SKIP LOCKED)"| PG
    Worker -->|"Fetch Render Bundle & Upload MP4/WebP"| Store
    Worker -->|"Load /render/:jobId via Internal Caddy"| Caddy
    Worker -->|"page.route() Allowlisted Tiles Only"| Tiles

    API -->|"Stage manifest + StartExecution"| Staging
    API -->|"StartExecution / DescribeExecution"| SFN
    SFN --> Lambda
    Lambda --> Staging
    Lambda -->|"HMAC-signed callback via Caddy"| Caddy
```

---

## 2. Medallion Telemetry Pipeline (`Bronze -> Silver -> Gold`)

Trip Animator avoids sending massive raw coordinate arrays (e.g., 20 tracks × 500k points) to the browser or recomputing telemetry metrics ad hoc during rendering. Every imported GPX or Strava activity flows through a deterministic medallion pipeline implemented in `packages/telemetry` and `dbt/`:

```mermaid
flowchart LR
    RawGPX["GPX Upload (<=25 MiB)"] -->|"defusedxml Subprocess (<=15s)"| Bronze["Bronze Layer (Raw GPX XML / Strava JSON in ObjectStore)"]
    StravaAPI["Strava Streams API"] --> Bronze

    Bronze -->|"Polars Vectorized Transform"| Silver["Silver Layer (Canonical GeoParquet + Multi-LOD Geometries)"]
    Silver -->|"DuckDB Spatial + dbt-duckdb"| Gold["Gold Layer (Trip/Stage KPI Marts + Data Quality Tests)"]

    Silver -->|"LTTB Downsampling (<=2000 pts)"| ChartAPI["Elevation / Speed / Grade Chart API"]
    Silver -->|"Simplified LOD (z0-z14)"| PreviewAPI["Fast Map Preview GeoJSON / Binary API"]
    Silver -->|"Exact Timeline + Stage Transitions"| RenderWorker["Playwright Render Harness (/render/:jobId)"]
```

### Layer Contracts
1. **Bronze (`bronze/{project_id}/{stage_id}/{digest}.{ext}` in ObjectStore)**:
   - Immutable raw bytes of uploaded `.gpx` XML files and raw Strava activity + stream JSON responses.
   - Keyed by SHA-256 content digest and project/stage identifiers for auditability and reproducible reprocessing.
2. **Silver (`silver/{project_id}/{stage_id}.parquet` in ObjectStore via `Polars` + `PyArrow`)**:
   - Normalized point telemetry table stored as Snappy/Zstd GeoParquet:
     - `trip_id`, `stage_id`, `seq`, `ts_utc`, `lat`, `lon`, `lon_unwrapped`, `elev_m`, `delta_dist_m`, `cum_dist_m`, `speed_mps`, `grade_pct`, `hr_bpm`, `cadence`, `watts`, `segment_idx`, `is_moving`, `elapsed_s`, `is_trimmed`.
   - Applies antimeridian longitude unwrapping (`unwrap_longitudes`), coordinate validity filtering (`[-90, 90]`, `[-180, 180]`), consecutive duplicate point collapsing, non-destructive trim flags (`is_trimmed`), and multi-LOD geometry simplification (`full`, `medium`, `low`) so map rendering stays responsive at 100k+ points.
3. **Gold (`dbt/` via `dbt-duckdb` + DuckDB `spatial`)**:
   - Declarative SQL models transforming Silver GeoParquet into trip and stage KPI marts (`total_distance_m`, `elevation_gain_m`, `elevation_loss_m`, `moving_seconds`, `elapsed_seconds`, `avg_moving_speed_mps`, `max_speed_mps`, `vam_m_per_h`, `max_grade_pct`, `avg_hr_bpm`, `avg_watts`).
   - Enforces dbt data quality tests (`not_null`, valid coordinate bounds, monotonic `cum_dist_m` per stage).
   - One DuckDB file per user (`gold/users/{user_id}/trip_analytics.duckdb`); the API opens only the authenticated user's file, so no mart needs a user id column.
   - Serves low-latency LTTB-downsampled telemetry series for synchronized `uPlot` elevation/speed scrubbing in the Editor.

---

## 3. Deterministic 1:1 WYSIWYG Render Pipeline

A core architectural upgrade over v1 is eliminating preview/export divergence and redundant per-frame MapLibre rendering:

```mermaid
sequenceDiagram
    participant UI as Editor SPA
    participant API as FastAPI API
    participant PG as PostgreSQL 17
    participant W as Render Worker
    participant C as Headless Chromium (/render/:jobId)
    participant F as FFmpeg + ffprobe
    participant S as ObjectStore

    UI->>API: POST /api/v1/projects/{id}/renders (Idempotency-Key + revision)
    API->>PG: Validate spec & insert render_jobs (status=queued)
    API-->>UI: 202 Accepted (jobId)
    UI->>API: Subscribe SSE /api/v1/renders/{jobId}/events

    W->>PG: SELECT ... FOR UPDATE SKIP LOCKED (lease 120s)
    W->>C: Launch Chromium with page.route() SSRF/allowlist guard
    C->>API: Load /render/{jobId} route + Silver timeline/LOD
    loop frame = 0 .. total_frames - 1
        W->>C: window.__TRIP_RENDERER__.setFrame(frame)
        alt fit-track mode (frame > 0 & camera static)
            Note over C: Reuse cached static base map canvas; update Deck.gl route + SVG/HTML HUD only
        else follow-marker or 3D camera change
            C->>C: Update camera + Deck.gl Trips/PathLayer + HUD, await map.idle
        end
        W->>C: Capture RGBA/PNG frame buffer
        W->>F: Write frame to stdin pipe
        opt Every N frames
            W->>PG: Renew job lease & update progress_pct
        end
    end
    F->>F: Encode H.264 (libx264, yuv420p, +faststart) + ffprobe verify + extract WebP thumbnail
    W->>S: Upload outputs/{jobId}.mp4 & outputs/{jobId}.webp
    W->>PG: Mark job succeeded & record audit_events
    API-->>UI: SSE event (succeeded, download & inline video URL)
```

The harness page (`RenderHarnessPage`) reads the manifest from `window.__TRIP_RENDER_MANIFEST__` and exposes `window.__TRIP_RENDERER__` (`ready`, `setFrame`); the worker waits for `ready` before seeking frames (`apps/worker/src/trip_worker/renderer.py`).

With GPU mode disabled, Chromium uses Mesa Lavapipe for software Vulkan WebGL2 by default, or SwiftShader when `WORKER_CPU_RENDERER=swiftshader`. Set `WORKER_GPU_ENABLED=true` to request Chromium ANGLE Vulkan hardware WebGL2 instead; Docker deployments need a host/device override for GPU access. FFmpeg continues to encode H.264 with CPU `libx264` in all modes.

### Key v1 Fixes Incorporated by Design
- **WYSIWYG 1:1 Parity**: Browser preview and server export share the exact same React + MapLibre GL JS v5 + Deck.gl + crisp HTML/SVG vector HUD components (`statisticsPanel` no longer uses the 5×5 pixel bitmap font missing `J/Q/X/Z/+/%,`).
- **`fit-track` Base Frame Caching**: When the camera is stationary (`fit-track` and holds), MapLibre base tiles are frozen instead of re-rendering 900+ redundant tile passes.
- **`follow-marker` Dynamic Camera**: `follow-marker` tracks an active zoom/pitch/bearing viewport around the moving marker rather than locking at full-trip `fit-track` zoom.
- **Stage & Transition Fidelity**: `showOvernightStops` is wired end-to-end; `stage_colors` and `stage_transitions` (`none`, `bed`, `meal`, `coffee`, `tent`, `transport`) validate against actual project stage IDs; 5s watermarked preview preserves proportional trail duration.

---

## 4. AWS Remote Render Path (Step Functions + Lambda)

`RENDER_BACKEND=local` (default) leaves rendering to the Compose `worker`. With `RENDER_BACKEND=aws_sfn_lambda`, the API dispatches jobs to an AWS Step Functions state machine whose tasks run the worker code as a container-image Lambda. The AWS resources live in `infra/terraform/standalone-remote-render` (`main.tf`); the API side is `apps/api/src/trip_api/render_backends.py` (`AwsSfnLambdaBackend`) and `apps/api/src/trip_api/remote_renders.py`; the Lambda entry point is `trip_worker.lambda_handler.handler` (`infra/docker/Dockerfile.worker-aws-lambda`).

```mermaid
sequenceDiagram
    participant API as FastAPI API (outbox loop)
    participant S as S3 staging bucket
    participant SF as Step Functions
    participant L as Render Lambda
    participant C as Caddy -> API

    API->>S: put staging/{jobId}/manifest.json + photos
    API->>SF: StartExecution (job_id, keys, chunk sizes, callback_url)
    SF->>L: action=prepare
    alt frames <= chunk threshold
        SF->>L: action=render_single
    else chunked
        SF->>L: Map of action=render_chunk (MaxConcurrency = sfn_max_concurrency)
        SF->>L: action=finalize
    end
    L->>S: upload chunks / output.mp4 / output.webp
    L-->>C: POST /api/v1/internal/render-callbacks (X-Trip-Timestamp + X-Trip-Signature)
    loop every RENDER_REMOTE_DISPATCH_INTERVAL_S
        API->>SF: DescribeExecution (reconcile state)
    end
    API->>S: download output (or direct S3 copy into the ObjectStore bucket)
    API->>API: mark job succeeded, record usage cost from GetExecutionHistory
    Note over SF,L: Any task error routes to ReportFailure (action=report_failure) then Fail
```

- **Dispatch**: `process_remote_renders_once` runs inside the API process as a loop started by the app lifespan when the backend is remote and `RENDER_REMOTE_DISPATCH_INTERVAL_S` > 0 (`apps/api/src/trip_api/main.py`); `trip_api.cli process-remote-renders` runs the same cycle by hand. `RENDER_REMOTE_MAX_INFLIGHT`, `RENDER_REMOTE_MAX_ATTEMPTS`, `RENDER_REMOTE_CHUNK_THRESHOLD_FRAMES`, `RENDER_REMOTE_CHUNK_SIZE_FRAMES` and `RENDER_REMOTE_PREROLL_FRAMES` shape it.
- **State machine** (`aws_sfn_state_machine.render`): `Prepare` -> `SelectMode` -> `RenderSingle`, or the `RenderChunks` Map -> `Finalize`. `Prepare`, `RenderSingle`, `RenderChunks` and `Finalize` catch `States.ALL` into `ReportFailure`, which ends in the `FailExecution` state.
- **Callback**: the Lambda posts `running`, `succeeded` and `failed` events to `{RENDER_CALLBACK_BASE_URL}/api/v1/internal/render-callbacks`, signed with `HMAC-SHA256(RENDER_CALLBACK_SECRET, "{timestamp}." + raw_body)` in `X-Trip-Signature` and `X-Trip-Timestamp` (`sign_render_callback`, `verify_render_callback_signature` in `packages/telemetry/src/trip_telemetry/render_manifest.py`; 300 s maximum clock skew). The endpoint answers 404 when `RENDER_CALLBACK_SECRET` is empty. The callback URL must be `https://` (`_post_callback_pinned`). Callbacks are best effort: the API also polls `DescribeExecution`.
- **Egress**: the Lambda callback request goes through the same SSRF guard and IP pinning as the worker proxy (`apps/worker/src/trip_worker/lambda_handler.py`, `_post_callback_pinned`).
- **Credentials**: the API uses `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` (or the default AWS chain); `dispatcher` IAM policy in `main.tf` allows `states:StartExecution`, `DescribeExecution`, `GetExecutionHistory`, `StopExecution` and the `staging/*` S3 prefix only.

---

## 5. Service & Container Topology (`infra/compose.yaml`)

| Service | Image / Build | Port | Purpose & Runtime Hardening |
| :--- | :--- | :--- | :--- |
| `caddy` | `caddy:2.11.9-alpine` | `80`, `443` | Reverse proxy (`/api/*`, `/health` -> `api:8000`; `/*` -> `web:8080`), TLS, HSTS, strict CSP, `25MB` max upload body |
| `web` | `infra/docker/Dockerfile.web` (`nginxinc/nginx-unprivileged:alpine`) | `8080` (internal) | Serves built Vite React 19 SPA with SPA fallback; non-root UID `101`, `read_only`, `cap_drop: ALL` |
| `api` | `infra/docker/Dockerfile.api` (`python:3.12-slim` + `uv`) | `8000` (internal) | FastAPI REST/SSE API, DuckDB/Polars orchestration; non-root UID `10001`, `read_only`, `tmpfs /tmp`, `cap_drop: ALL` |
| `migrate` | `infra/docker/Dockerfile.api` | — | Runs `alembic upgrade head` against PostgreSQL before `api`/`worker` start |
| `ingest` | `infra/docker/Dockerfile.api` (`trip-animator-v2-api:local`) | — | Runs `python -m trip_api.cli process-ingest-jobs --loop --poll-interval-s 5 --reap-interval-s 3600`: drains Strava webhook `ingest_jobs`, processes queued Weather Sync jobs (`WEATHER_SYNC_BUDGET_S` per loop iteration) and runs the retention reaper hourly; on the `backend` network only; non-root UID `10001`, `read_only`, `tmpfs /tmp:size=64M`, `cap_drop: ALL` |
| `worker` | `infra/docker/Dockerfile.worker` (`python:3.12-slim` + `uv` + Playwright + FFmpeg) | — | Polls `render_jobs` via `SKIP LOCKED`, drives `/render/:jobId`, encodes MP4; non-root UID `10001`, `read_only`, `tmpfs /tmp:size=2G`, `shm_size: 1gb`, `cap_drop: ALL` |
| `postgres` | `postgres:17.6-bookworm` | `5432` (loopback) | Primary OLTP store and lease-based render queue with `pg_isready` healthcheck |
| `minio` | `rustfs/rustfs:1.0.5` | `9000`, `9001` (loopback) | S3-compatible Bronze/Silver/Gold/Output object storage in Compose |
| `minio-init` | `infra/docker/Dockerfile.api` (`trip-animator-v2-api:local`) | — | Idempotently provisions `S3_BUCKET` via `boto3` on startup |
| `airflow-init` | `infra/docker/Dockerfile.airflow` (`python:3.12-slim` + Airflow 3) | — | Idempotently creates dedicated `${AIRFLOW_DB:-airflow}` PostgreSQL database and runs `airflow db migrate` |
| `airflow` | `infra/docker/Dockerfile.airflow` (supervised API server, scheduler, DAG processor, and triggerer) | `8081` (loopback) | Required Strava Vault sync orchestrator; also runs `trip_dbt_gold_pipeline` and `trip_platform_maintenance_and_audit`; non-root UID `10001`, `read_only`, `cap_drop: ALL`. Library browsing and GPX import remain independent of Airflow availability. |

Optional services of `infra/compose.observability.yaml` (profile `observability`) are listed in section 6. `infra/compose.worker-gpu.yaml` adds a DRM render node and `group_add` (`WORKER_GPU_RENDER_GID`, required) to `worker`.

---

## 6. Observability Stack (`infra/compose.observability.yaml`)

Monitoring is opt-in: every service in the overlay carries `profiles: [observability]`, so the base stack never starts it. `infra/scripts/apply-observability.sh` starts or stops it from `OBSERVABILITY_ENABLED` (`true` needs `METRICS_TOKEN` and the files `secrets/grafana_admin_password` and `secrets/grafana_pg_costs_password`); `infra/scripts/smoke-observability.sh` exercises it end to end. Details are in [OPERATIONS.md](OPERATIONS.md#observability-and-retention-reaper).

| Service | Image | Purpose |
| :--- | :--- | :--- |
| `prometheus` | `prom/prometheus:v3.12.0` | Scrapes `api:8000/metrics` with the `metrics_token` secret, plus the probes below; 15 d / 1 GB TSDB retention (`infra/observability/prometheus.yaml`) |
| `grafana` | `grafana/grafana:13.0.1` | Dashboards (`api`, `costs`, `http`, `ingest`, `services`) with Prometheus, Loki and a read-only PostgreSQL cost datasource (role `grafana_cost_ro`); anonymous access and sign-up off; published only on `127.0.0.1:${GRAFANA_LOCAL_PORT:-3001}` |
| `service-probes` | `prom/blackbox-exporter:v0.29.1` | HTTP probes of `caddy`, `web`, RustFS and Airflow health (`infra/observability/service-probes.yaml`) |
| `editor-probe` | `trip-animator-v2-worker:local` (`pull_policy: never`) | Synthetic editor startup check against `EDITOR_PROBE_ORIGIN` with the account in the `editor_probe_config` secret (`infra/observability/editor-probe.py`) |
| `disk-metrics` | `python:3.12-slim` | Free bytes of the filesystem behind Docker volumes, read from an empty `disk_sample` volume (`infra/observability/disk-exporter.py`) |
| `loki` | `grafana/loki:3.7.10` | Log store, 168 h retention (`infra/observability/loki.yaml`) |
| `alloy` | `grafana/alloy:v1.22.0` | Collects container logs of `api`, `worker`, `ingest`, `web`, `caddy`, `airflow`, `postgres` and `minio` through the Docker socket, and receives the operational events that `api`, `worker` and `ingest` send over UDP to `OPERATIONAL_EVENTS_HOST=alloy` (ports 1514 to 1516); pushes to Loki (`infra/observability/config.alloy`) |

The `observability` network is `internal: true`; `grafana` also joins `grafana_access` for its loopback port, and `service-probes`, `editor-probe` and `alloy` bridge into `backend` or `edge` to reach their targets. The `alloy` container mounts `/var/run/docker.sock` read-only; see [THREAT_MODEL.md](THREAT_MODEL.md).

---

## 7. Configuration Contract (`.env.example`)

All services derive runtime configuration from the repository root `.env` contract. Every variable below appears in `.env.example`, either active or as a commented default. The "Read by" column names the code that consumes it: `api` is `apps/api/src/trip_api/config.py` (also used by the `ingest`, `migrate` and `airflow` containers, which share the `x-app-env` block of `infra/compose.yaml`), `worker` is `apps/worker/src/trip_worker/config.py`, `compose` is `infra/compose.yaml` or an overlay, and `airflow` is `airflow/src/trip_airflow` or `packages/marked-trails`.

| Area | Variables | Read by |
| :--- | :--- | :--- |
| Runtime | `APP_ENV`, `LOG_LEVEL`, `DEV_AUTH_ENABLED`, `REGISTRATION_ENABLED`, `UVICORN_WORKERS` | `api`, `compose` (`UVICORN_WORKERS` is read by `infra/docker/Dockerfile.api`) |
| Registration & Turnstile | `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET_KEY` (both or neither), `CADDY_TURNSTILE_CSP_ORIGIN` | `api`, Caddy CSP |
| Email | `PUBLIC_BASE_URL`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS`, `EMAIL_VERIFICATION_TTL_HOURS`, `PASSWORD_RESET_TTL_MINUTES` | `api` |
| Database | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_PORT`, `DATABASE_URL`, `COMPOSE_DATABASE_URL`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_ISOLATED_POOL_SIZE`, `DB_ISOLATED_MAX_OVERFLOW`, `DB_POOL_TIMEOUT_S`, `DB_POOL_RECYCLE_S` | `api`, `worker` (`DATABASE_URL`), `compose` |
| Security | `SESSION_SECRET` (min 32 bytes), `SESSION_COOKIE_NAME`, `SESSION_TTL_HOURS`, `TOKEN_ENCRYPTION_KEY` (base64 32-byte AES-256-GCM key), `ALLOWED_ORIGINS` (`COMPOSE_ALLOWED_ORIGINS` in Compose), `FORWARDED_ALLOW_IPS`, `METRICS_TOKEN` | `api`, `compose` |
| Rate limits | `RATE_LIMIT_<ACTION>_MAX` and `RATE_LIMIT_<ACTION>_WINDOW_S` for `LOGIN`, `REGISTER`, `VERIFY_EMAIL`, `RESEND_VERIFICATION`, `FORGOT_PASSWORD`, `RESET_PASSWORD`, `GOOGLE_AUTH`, `GPX`, `PHOTO`, `STRAVA_IMPORT`, `STRAVA_WEBHOOK`, `SHARE`, `RENDER`, `VOUCHER_REDEEM`, `WEATHER_SYNC` (plus `*_ACCOUNT_MAX` for `LOGIN`, `REGISTER`, `RESEND_VERIFICATION`, `FORGOT_PASSWORD`), `RATE_LIMIT_RETENTION_HOURS` | `api` |
| Quotas & retention | `MAX_PROJECTS_PER_USER`, `MAX_STAGES_PER_PROJECT`, `MAX_ACTIVE_RENDERS_PER_USER`, `SERVER_RENDER_MAX_DURATION_S`, `SERVER_RENDER_MAX_FPS_LOCAL`, `SERVER_RENDER_MAX_FPS_REMOTE`, `RENDER_RETENTION_DAYS` | `api`, `compose` |
| Object storage | `OBJECT_STORE_BACKEND` (`local` or `s3`), `LOCAL_OBJECT_STORE_DIR`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_BUCKET`, `S3_REGION`, `COMPOSE_OBJECT_STORE_BACKEND`, `COMPOSE_S3_ENDPOINT_URL`, `GOLD_OUTPUT_DIR`, `GOLD_SYNC_INTERVAL_S` | `api`, `worker`, `compose`, `airflow` (`GOLD_OUTPUT_DIR`) |
| Strava | `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET`, `STRAVA_REDIRECT_URI`, `STRAVA_VERIFY_TOKEN`, `STRAVA_WEBHOOK_SUBSCRIPTION_ID`, `STRAVA_API_BASE_URL`, `STRAVA_DAILY_SYNC_INTERVAL_S`, `STRAVA_LOGIN_SYNC_COOLDOWN_S`, `STRAVA_MANUAL_SYNC_LIMIT`, `STRAVA_MANUAL_SYNC_WINDOW_S` | `api` |
| Activity Library reuse readiness | `REUSE_STATUS_BUDGET_S` (time budget of one reuse-status request, default 5), `REUSE_BACKFILL_BATCH_SIZE` (rows the minute Airflow DAG verifies per run, default 100), `REUSE_BACKFILL_BUDGET_S` (its time budget per run, default 20) | `api` |
| Google sign-in | `GOOGLE_AUTH_CLIENT_ID`, `GOOGLE_AUTH_CLIENT_SECRET` (both or neither), `GOOGLE_AUTH_REDIRECT_URI` (https in production) | `api` |
| Marked Trails and Summit Names | `MARKED_TRAILS_BASE_URL` (root-relative path or https URL of the trail store that holds `current.json`; empty turns the overlay off, and the API, the worker and Airflow also read the Summit Names file of the current build from it), `TRIP_SUMMIT_NAMES_CACHE_DIR` (local cache of that file) | `api`, `worker`, `airflow`, `packages/telemetry` |
| Marked Trails publisher and builder | `MARKED_TRAILS_STORE`, `MARKED_TRAILS_S3_BUCKET`, `MARKED_TRAILS_S3_PREFIX`, `MARKED_TRAILS_STORE_DIR`, `MARKED_TRAILS_BUILD_BACKEND` (`local` or `fargate`), `MARKED_TRAILS_FARGATE_CLUSTER`, `MARKED_TRAILS_FARGATE_TASK_DEFINITION`, `MARKED_TRAILS_FARGATE_SUBNETS`, `MARKED_TRAILS_FARGATE_SECURITY_GROUPS`, `MARKED_TRAILS_FARGATE_TIMEOUT_SECONDS` | `packages/marked-trails` CLI, `airflow` |
| Weather Sync | `VISUAL_CROSSING_API_KEY` (read by the API and the ingest worker; empty disables Weather Sync), `WEATHER_SYNC_BUDGET_S` (Weather Sync seconds per ingest loop iteration) | `api` (`ingest`) |
| Rendering & egress allowlist | `MAP_TILE_ALLOWLIST` (`CADDY_TILE_CSP_ORIGINS` for the CSP; the API, worker and Compose defaults differ, and `.env.example` follows Compose), `RENDER_BASE_URL` (`COMPOSE_RENDER_BASE_URL` in Compose), `WORKER_CONCURRENCY`, `WORKER_GPU_ENABLED`, `WORKER_CPU_RENDERER`, `WORKER_GPU_DEVICE`, `WORKER_GPU_RENDER_GID`, `TILE_CACHE_DIR`, `TILE_CACHE_MAX_BYTES` | `worker`, `api`, `compose` |
| Worker tuning | `WORKER_BROWSER_MAX_RENDERS`, `CHUNK_THRESHOLD_FRAMES`, `CHUNK_SIZE_FRAMES`, `CHUNK_PREROLL_FRAMES`, `LEASE_SECONDS`, `LEASE_HEARTBEAT_INTERVAL_SECONDS`, `LEASE_RENEW_INTERVAL_FRAMES`, `MAX_ATTEMPTS`, `POLL_INTERVAL_SECONDS`, `RETRY_BACKOFF_SECONDS`, `OUTPUT_TTL_HOURS`, `FRAME_FORMAT`, `RENDER_READY_TIMEOUT_MS`, `RENDER_NAV_RETRY_TIMEOUT_SECONDS`, `RENDER_NAV_RETRY_BASE_DELAY_SECONDS`, `RENDER_FRAME_TIMEOUT_MS`, `FFMPEG_TIMEOUT_SECONDS`, `FFPROBE_TIMEOUT_SECONDS`, `MAX_MANIFEST_POINTS_PER_STAGE`, `MAX_TOTAL_MANIFEST_POINTS`, `CHROMIUM_NO_SANDBOX`, `WORKER_LOCAL_SPA_DIR` (the last two are for the Lambda image) | `worker` |
| Remote render | `RENDER_BACKEND` (`local` or `aws_sfn_lambda`), `AWS_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `RENDER_AWS_STATE_MACHINE_ARN`, `RENDER_AWS_STAGING_BUCKET`, `RENDER_AWS_ENDPOINT_URL`, `RENDER_CALLBACK_BASE_URL`, `RENDER_CALLBACK_SECRET`, `RENDER_REMOTE_CHUNK_THRESHOLD_FRAMES`, `RENDER_REMOTE_CHUNK_SIZE_FRAMES`, `RENDER_REMOTE_PREROLL_FRAMES`, `RENDER_REMOTE_DISPATCH_INTERVAL_S`, `RENDER_REMOTE_MAX_ATTEMPTS`, `RENDER_REMOTE_MAX_INFLIGHT` | `api` (the Lambda reads `AWS_REGION`, `RENDER_AWS_ENDPOINT_URL`, `RENDER_CALLBACK_SECRET` in `lambda_handler.py`) |
| Cost model | `COST_AWS_LAMBDA_GB_SECOND_USD`, `COST_AWS_LAMBDA_REQUEST_USD`, `COST_AWS_SFN_TRANSITION_USD`, `COST_AWS_LAMBDA_DEFAULT_MEMORY_MB`, `COST_LOCAL_RENDER_HOUR_USD`, `COST_WEATHER_RECORD_USD` | `api`, `worker` (`COST_LOCAL_RENDER_HOUR_USD`) |
| Airflow orchestration | `AIRFLOW_PORT`, `AIRFLOW_DB`, `AIRFLOW_FERNET_KEY`, `AIRFLOW_API_SECRET_KEY`, `AIRFLOW_JWT_SECRET`, `AIRFLOW_SIMPLE_AUTH_USERS` (`username:role` entries, default `admin:admin`) | `compose` |
| Edge & Compose | `DOMAIN`, `CADDY_HTTP_PUBLISH`, `CADDY_HTTPS_PUBLISH`, `COMPOSE_PROJECT_NAME` | `compose`, Caddy, `apply-observability.sh` |
| Observability | `OBSERVABILITY_ENABLED`, `METRICS_TOKEN`, `GRAFANA_LOCAL_PORT`, `EDITOR_PROBE_ORIGIN`, `EDITOR_PROBE_CONFIG_FILE` | `infra/scripts/apply-observability.sh`, `compose` |
| Backups | `BACKUP_DIR`, `BACKUP_RETENTION_DAYS`, `BACKUP_S3_URI`, `BACKUP_S3_ENDPOINT_URL` | `scripts/backup-vps.sh` |

Not in `.env.example` on purpose: `GRAFANA_ADMIN_PASSWORD` and `GRAFANA_PG_COSTS_PASSWORD` (`apply-observability.sh` exports them from the files under `secrets/`), and variables Compose sets itself (`OPERATIONAL_EVENTS_HOST`, `TRIP_DBT_PROJECT_DIR`, `MARKED_TRAILS_WORK_DIR`, `AIRFLOW__*`).

In Docker Compose (`infra/compose.yaml`), internal service discovery overrides host-oriented `localhost` URLs (`postgres:5432`, `http://minio:9000`, `http://caddy:80`) while preserving credential and secret injection from the root env file.
