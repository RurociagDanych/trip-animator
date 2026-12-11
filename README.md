# trip-animator

[![CI](https://github.com/RurociagDanych/trip-animator/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/RurociagDanych/trip-animator/actions/workflows/ci.yml)

Trip Animator turns GPX or TCX tracks (FIT files are parsed too, but manual FIT import is not yet validated) or Strava activities, via an optional OAuth app you configure, into an animated multi-day trip film.

A browser editor lets you arrange stages, preview the synchronized map and elevation/speed telemetry, and export an MP4. Sharing and playback views are included.

![Local Trip Animator editor showing five consecutive cycling days on a loaded basemap, with elevation and speed telemetry](docs/demo/real-route-editor.png)

The screenshot is from the running local editor: five consecutive cycling days (August 1–5), nine GPX stages totaling 751.0 km, published with the route owner's permission. Source activity files and photos are not in this repository. For a demo without personal data, run `python docs/demo/generate_synthetic_gpx.py /path/to/demo.gpx` and import the result into a new trip.

Basemap: [OpenFreeMap](https://openfreemap.org), © [OpenMapTiles](https://openmaptiles.org) and © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).

## Status

Active, self-hosted. Last substantive change: 2026-12-08. See [docs/OPERATIONS.md](docs/OPERATIONS.md) for what has and has not been validated.

## Architecture

```mermaid
flowchart TB
    Browser["Browser SPA (React 19, MapLibre, Deck.gl, uPlot)"]
    Caddy["Caddy 2 Edge (:80/:443, TLS, CSP, HSTS, 25MB cap)"]
    Web["Static Web (nginx-unprivileged :8080)"]
    API["FastAPI API (:8000, Argon2id, CSRF, PKCE, DuckDB)"]
    Ingest["Ingest Worker (Strava webhook jobs, Weather Sync, reaper)"]
    Worker["Render Worker (SKIP LOCKED, Playwright Chromium, FFmpeg)"]
    Airflow["Airflow 3 (Strava sync, dbt Gold build, maintenance; UI on 127.0.0.1:8081)"]
    PG[("PostgreSQL 17 (OLTP + Render Lease Queue)")]
    Store[("ObjectStore (RustFS S3 in Compose / Local FS: Bronze, Silver, Outputs)")]
    Remote["Optional remote render (AWS Step Functions + Lambda, RENDER_BACKEND=aws_sfn_lambda)"]
    Obs["Optional observability profile (Prometheus, Grafana, Loki, Alloy)"]

    Browser -->|"HTTPS / Cookie + X-CSRF-Token"| Caddy
    Caddy -->|"/*"| Web
    Caddy -->|"/api/*, /health, /ready"| API
    API --> PG
    API --> Store
    API -.->|"dispatch"| Remote
    Ingest --> PG
    Ingest --> Store
    Airflow --> PG
    Airflow --> Store
    Worker -->|"FOR UPDATE SKIP LOCKED"| PG
    Worker -->|"Silver Parquet / MP4 + WebP"| Store
    Worker -->|"Load /render/:jobId"| Caddy
    Obs -.->|"scrape and logs"| API
```

Data flows Bronze (raw GPX/Strava payloads) → Silver (Parquet via Polars) → Gold (dbt-duckdb marts). Details in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

### Key design decisions

- **Editor and render harness share one React/map presentation.** The worker drives the `/render/$jobId` route of the same SPA, so exported frames match the preview. Trade-off: rendering needs a headless Chromium and map-tile access, and render cost depends on the host.
- **Columnar ingestion pipeline (Polars/PyArrow → Parquet, DuckDB/dbt for analytics).** Telemetry is normalized once into a canonical point schema with multi-LOD simplification and queried with DuckDB, so charts and map geometry stay responsive on large tracks. Trade-off: more moving parts than storing points in PostgreSQL.
- **Separate async render worker on a PostgreSQL queue.** Jobs are leased with `FOR UPDATE SKIP LOCKED`, so long renders never block editing and no extra broker is needed. Trade-off: throughput is bounded by PostgreSQL polling and worker count.
- **Untrusted GPX is parsed in an isolated subprocess.** `defusedxml` with hard size, depth and time limits contains malformed or hostile files. Trade-off: per-upload process overhead.
- **Airflow is required for Strava Vault synchronization.** It runs alongside the default Compose stack; library browsing and GPX import remain available without it, while sync requests wait for recovery. Other scheduled DAGs are opt-in. Trade-off: an additional service to operate.
- **Fail-closed production config.** With `APP_ENV=production` the API refuses to start on dev auth, weak secrets or missing S3 credentials. Trade-off: more required configuration. See [SECURITY.md](SECURITY.md).

### Scale and limits

| Limit | Value | Source |
| :--- | :--- | :--- |
| GPX upload size | 25 MiB | `MAX_GPX_BYTES` in `packages/telemetry/src/trip_telemetry/gpx_parser.py`; Caddy `max_size 25MB` in `infra/Caddyfile` |
| Tracks / segments / points per GPX | 20 / 1,000 / 500,000 | `MAX_TRACKS`, `MAX_SEGMENTS`, `MAX_POINTS` in `gpx_parser.py` |
| GPX parse timeout | 15 s | `PARSE_TIMEOUT_SECONDS` in `gpx_parser.py` |
| Photo upload size | 15 MiB | `MAX_PHOTO_BYTES` in `apps/api/src/trip_api/routers/photos.py` |
| Render artifact retention | 7 days (default) | `RENDER_RETENTION_DAYS` in `infra/compose.yaml` |

### Repository layout

| Path | Contents |
| :--- | :--- |
| `apps/web` | React 19 + TypeScript editor and `/render/$jobId` frame harness |
| `apps/api` | FastAPI backend: auth, authoring, GPX/TCX/FIT and Strava ingestion, DuckDB queries |
| `apps/worker` | Playwright + FFmpeg render worker |
| `packages/telemetry` | GPX parser, Silver ETL, simplification, downsampling |
| `packages/object-store` | Shared Local and S3-compatible object store (`trip_object_store`) |
| `packages/marked-trails` | Build-and-publish CLI for Marked Trails PMTiles, with its Java Planetiler profile |
| `dbt/` | Silver → Gold SQL models and tests |
| `airflow/` | Airflow 3 project: Strava Vault sync, dbt Gold build, Silver backfill, platform maintenance and the manual Marked Trails build DAGs |
| `infra/` | Docker Compose (stack, observability and worker GPU overlays), Caddy, nginx, Dockerfiles, AWS Terraform |
| `scripts/` | Local bootstrap, VPS backup and publication secret gate scripts with their tests |
| `.github/` | CI workflow (`ci.yml`) and manual VPS deployment workflow (`deploy-vps.yml`) |
| `docs/` | Architecture, operations, threat model, deployment, glossary and spec summary documents, plus demo assets (see [Docs index](#docs-index)) |

## Quick start

Prerequisites:

- Python 3.12 or 3.13 (`requires-python` is `>=3.12,<3.14`) with [`uv`](https://docs.astral.sh/uv/)
- Node.js 24 (the version CI and the web image use) with [`pnpm`](https://pnpm.io/) 11 (`packageManager` pins 11.21.0)
- Docker Engine with the Docker Compose plugin (the bootstrap starts this repo's PostgreSQL service)
- `ffmpeg` and Playwright Chromium are optional; install them only if running the local render worker

```bash
make bootstrap                      # .env, deps, local PostgreSQL, migrations
uv run python -m trip_api.cli create-user --email rider@example.com \
  --password "<choose-a-password>" --display-name "Rider"
make dev-api                        # FastAPI on :8000
make dev-web                        # Vite on :5173
```

### Apache Airflow 3 orchestration (required for Strava sync)

Airflow is included in the default Compose stack and is required to execute Strava Vault synchronization. Catalog browsing and GPX import remain available when it is stopped; sync requests stay queued until it recovers. The isolated project (`airflow/pyproject.toml`) uses a dedicated PostgreSQL database (`${AIRFLOW_DB:-airflow}`), avoiding application migration collisions. The supervised single-host runtime exposes its UI only on loopback `127.0.0.1:${AIRFLOW_PORT:-8081}` (`read_only: true`, UID `10001`). API and execution JWT keys are persisted in the Airflow logs volume unless explicitly configured. The compose file creates DAGs paused (`AIRFLOW__CORE__DAGS_ARE_PAUSED_AT_CREATION`); only the sync DAG is unpaused at start, so every other DAG is opt-in. The project has five DAGs:

- `trip_dbt_gold_pipeline` (`0 * * * *`): Builds one Gold DuckDB per user: stages that user's Silver GeoParquet objects locally, runs `dbt-duckdb`, atomically swaps `users/{user_id}/trip_analytics.duckdb` into `GOLD_OUTPUT_DIR`, verifies mart parity, and uploads to `gold/users/{user_id}/trip_analytics.duckdb` (S3 backend) after validation. Publishing happens on any S3 backend, including RustFS (the compose service named `minio`), although the compose API reads the shared volume.
- `trip_strava_incremental_sync` (`* * * * *`): Drains the durable Vault queue in bounded batches (manual syncs, Login Syncs, Daily Syncs, historical backfills, rate-limited retries, webhooks, and one-time track enrichment), verifies a bounded batch of Activity Library tracks that lack a stored reuse verification, and schedules a rolling Daily Sync once per 24 hours after each user's last completed sync (configurable via `STRAVA_DAILY_SYNC_INTERVAL_S`). Manual triggers enforce a rolling Manual Sync Budget (default 3 per hour per user). Activities without GPS are retained; synchronization never creates projects or stages. Tokens remain out of XCom.
- `trip_platform_maintenance_and_audit` (`0 3 * * *`): Executes `reap_expired`, reconciles PostgreSQL `Stage`/`RenderJob` records against `ObjectStore`, and validates Silver GeoParquet schemas and metadata.
- `trip_silver_backfill` (`*/5 * * * *`): Drains Strava webhook `ingest_jobs` and replays outdated Bronze objects into Silver. Created paused.
- `trip_marked_trails_build` (no schedule, manual trigger with a `region` parameter): Builds the Marked Trails PMTiles for a Geofabrik region and publishes them to the configured store. Created paused.

```bash
# Start just the orchestrator (also included in normal docker compose up)
make airflow-up

# Stop execution without removing services or volumes
make airflow-down

# Run required Airflow DAG integrity and task behavior tests
make test-airflow
make lint-airflow
```

### Export an MP4

In the editor's **Export** tab, use the **Export MP4 (<resolution>)** button tagged **Local** to render the map on your device and download an MP4 without queuing a server job. This requires a secure context (HTTPS or localhost), accelerated WebGL, and WebCodecs support for H.264 at the chosen resolution and frame rate. GPU rendering does not guarantee hardware encoding: the browser may encode on the CPU.

Keep the editor’s Export panel and browser tab open until the download link appears. Local files are not added to server render history. You can still export on the server if local export is unavailable or fails.

For server-side hardware rendering, see [worker GPU setup](docs/OPERATIONS.md#worker-gpu-rendering).

## Configuration

Every variable in [`.env.example`](.env.example) belongs to a row below. Copy it to `.env` (`make bootstrap` does this when `.env` is absent) and set the values locally. Never commit `.env`. The full contract is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#5-configuration-contract-envexample).

| Area | Variables |
| :--- | :--- |
| Application runtime | `APP_ENV`, `LOG_LEVEL`, `OBSERVABILITY_ENABLED`, `DEV_AUTH_ENABLED`, `REGISTRATION_ENABLED`, `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET_KEY`, `CADDY_TURNSTILE_CSP_ORIGIN` |
| Email verification and SMTP | `PUBLIC_BASE_URL`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS`, `EMAIL_VERIFICATION_TTL_HOURS` |
| Database (PostgreSQL 17) | `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `DATABASE_URL` |
| Security and encryption | `SESSION_SECRET`, `TOKEN_ENCRYPTION_KEY`, `ALLOWED_ORIGINS` |
| Object storage (`local` or `s3`) | `OBJECT_STORE_BACKEND`, `LOCAL_OBJECT_STORE_DIR`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_BUCKET`, `S3_REGION` |
| Strava OAuth2 and sync budget | `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET`, `STRAVA_REDIRECT_URI`, `STRAVA_DAILY_SYNC_INTERVAL_S`, `STRAVA_LOGIN_SYNC_COOLDOWN_S`, `STRAVA_MANUAL_SYNC_LIMIT`, `STRAVA_MANUAL_SYNC_WINDOW_S` |
| Activity Library reuse readiness | `REUSE_STATUS_BUDGET_S`, `REUSE_BACKFILL_BATCH_SIZE`, `REUSE_BACKFILL_BUDGET_S` |
| Marked Trails overlay and Summit Names | `MARKED_TRAILS_BASE_URL` (empty turns the overlay off; the API, the worker and Airflow also read `summit_names.parquet` of the current build from it), `TRIP_SUMMIT_NAMES_CACHE_DIR` (optional local cache of that file, not set in `.env.example`), publisher: `MARKED_TRAILS_STORE`, `MARKED_TRAILS_S3_BUCKET`, `MARKED_TRAILS_S3_PREFIX`, `MARKED_TRAILS_STORE_DIR`; Airflow build: `MARKED_TRAILS_BUILD_BACKEND`, `MARKED_TRAILS_FARGATE_CLUSTER`, `MARKED_TRAILS_FARGATE_TASK_DEFINITION`, `MARKED_TRAILS_FARGATE_SUBNETS`, `MARKED_TRAILS_FARGATE_SECURITY_GROUPS`, `MARKED_TRAILS_FARGATE_TIMEOUT_SECONDS`; the s3 publisher reuses `AWS_REGION`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` |
| Weather Sync | `VISUAL_CROSSING_API_KEY` (empty disables Weather Sync), `WEATHER_SYNC_BUDGET_S` |
| Google OIDC Sign-In | `GOOGLE_AUTH_CLIENT_ID`, `GOOGLE_AUTH_CLIENT_SECRET`, `GOOGLE_AUTH_REDIRECT_URI` |
| Map tiles and render worker | `MAP_TILE_ALLOWLIST`, `RENDER_BASE_URL`, `WORKER_CONCURRENCY`, `WORKER_GPU_ENABLED`, `WORKER_CPU_RENDERER`, `WORKER_GPU_DEVICE`, `WORKER_GPU_RENDER_GID`, `AWS_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `RENDER_BACKEND`, `RENDER_AWS_*`, `RENDER_CALLBACK_*`, `RENDER_REMOTE_*`, `COST_*` (render and Weather Sync cost estimates) |
| Quotas, render caps and scaling | `UVICORN_WORKERS`, `MAX_PROJECTS_PER_USER`, `MAX_STAGES_PER_PROJECT`, `MAX_ACTIVE_RENDERS_PER_USER`, `SERVER_RENDER_MAX_DURATION_S`, `SERVER_RENDER_MAX_FPS_LOCAL`, `SERVER_RENDER_MAX_FPS_REMOTE` |
| Apache Airflow 3 | `AIRFLOW_PORT`, `AIRFLOW_DB`, `AIRFLOW_FERNET_KEY`, `AIRFLOW_API_SECRET_KEY`, `AIRFLOW_JWT_SECRET`, `AIRFLOW_SIMPLE_AUTH_USERS`, `GOLD_OUTPUT_DIR` |
| Docker Compose and reverse proxy | `DOMAIN`, `COMPOSE_ALLOWED_ORIGINS`, `CADDY_HTTP_PUBLISH`, `CADDY_HTTPS_PUBLISH` |

Production settings (`APP_ENV=production`, `METRICS_TOKEN`, secret overrides) are described in [docs/OPERATIONS.md](docs/OPERATIONS.md#docker-compose-deployment).

## Testing

```bash
# Workspace targets
make help           # list all Makefile targets
make lint           # ruff check (apps, packages, airflow, infra/scripts, scripts) + eslint
make format-check   # ruff format --check on the same paths
make typecheck      # mypy --strict (api, worker, telemetry, object-store, marked-trails, airflow) + tsc --noEmit
make test           # pytest over the pyproject testpaths (no docker marker) + vitest
make test-pg        # PostgreSQL-backed API and worker tests (pytest -m postgres)
make test-airflow   # Airflow and infra script tests (syncs the airflow project itself)
make test-marked-trails-image # Docker test: build and run the Marked Trails builder image
make dbt-parse      # uv run dbt parse --project-dir dbt --profiles-dir dbt
make dbt-build      # dbt build on synthetic Silver data
make compose-config # docker compose -f infra/compose.yaml --env-file .env.example config --quiet

# Individual package checks
uv run pytest apps/api/tests -v
uv run pytest apps/worker/tests -v
uv run pytest packages/telemetry/tests -v
uv run pytest packages/object-store/tests -v
uv run pytest -m "not docker" packages/marked-trails/tests -v
uv run ruff check apps/api
uv run mypy apps/api
pnpm --filter @trip-animator/web build
```

Run `make check` for the full local gate (`lint`, `format-check`, `typecheck`, `test`, `test-airflow`, `dbt-build`, `compose-config`). CI (`.github/workflows/ci.yml`) runs publication-secret scanning, Ruff and mypy, the Python tests (including PostgreSQL tests, which must not skip), dbt build, Airflow tests, web typecheck, lint, test and build, Compose config validation and `terraform fmt` plus `terraform validate` for `infra/terraform/environments/dev` and `prod`.

### Local worker benchmark

All three modes rendered the same project sample: 4 consecutive route stages and 11 photos, with a fit-track camera and cinematic photo stops. Each run used the same worker build, a fresh copy of the same warm tile cache, and a local Docker container limited to 2 vCPUs and pinned to the same two logical CPUs. Only GPU mode had access to the hardware GPU. This was a local benchmark, not a measurement on the deployed VPS.

| WebGL renderer | Wall time (one completed run per mode) |
| :--- | ---: |
| SwiftShader (CPU) | 304.82 s |
| Mesa Lavapipe (default CPU renderer) | 85.54 s |
| Intel UHD 620 (hardware Vulkan) | 20.67 s |

The WebGL2 backend was verified for each mode. Every export decoded successfully as a 21-second H.264 clip (315 frames, 720 × 900, 15 fps) and recorded 16 tile-cache hits with no misses. All 11 photos were visible in sampled frames from each clip. The benchmark supplied photo bytes from a local fixture, so it did not exercise production photo storage. Wall time includes rendering and FFmpeg encoding but excludes Chromium startup. GPU mode accelerates WebGL, not encoding. These are single-run results for this sample, not averages or estimates for the full project. Set `WORKER_CPU_RENDERER=swiftshader` to use the previous CPU renderer.

## Deployment

A VPS deployment exists.

- VPS (current deployment): the manual GitHub Actions workflow [`.github/workflows/deploy-vps.yml`](.github/workflows/deploy-vps.yml) (`workflow_dispatch`) connects to the VPS over SSH, checks out the requested Git ref, builds the Docker images, starts the Compose stack from `infra/compose.yaml` and verifies the health endpoint. See [docs/DEPLOY_VPS.md](docs/DEPLOY_VPS.md).
- Docker Compose stack: `infra/compose.yaml`, see [docs/OPERATIONS.md](docs/OPERATIONS.md#docker-compose-deployment). The monitoring stack (`infra/compose.observability.yaml`) and the GPU worker override (`infra/compose.worker-gpu.yaml`) are optional.
- AWS (optional): `infra/terraform/standalone-remote-render` provides the remote render Lambdas and the Marked Trails store; see [docs/OPERATIONS.md](docs/OPERATIONS.md#marked-trails-on-aws).

## Docs index

- [SECURITY.md](SECURITY.md): vulnerability reporting, publication safety and implemented security controls.
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): containers, telemetry pipeline, render pipeline and configuration contract.
- [docs/OPERATIONS.md](docs/OPERATIONS.md): local setup, Strava OAuth setup, Compose deployment, observability and Airflow.
- [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md): trust boundaries, threats and control matrix.
- [docs/DEPLOY_VPS.md](docs/DEPLOY_VPS.md): manual VPS deployment through GitHub Actions.
- [docs/GLOSSARY.md](docs/GLOSSARY.md): Activity Library, trip playback, render execution and credits terminology.
- [docs/specs/SPEC_SUMMARY.md](docs/specs/SPEC_SUMMARY.md): summary of the feature specifications and design decisions.
- [docs/demo/generate_synthetic_gpx.py](docs/demo/generate_synthetic_gpx.py): generates a synthetic GPX demo track.
- [docs/demo/real-route-editor.png](docs/demo/real-route-editor.png): editor screenshot shown at the top of this README.

## Known gaps

- Not yet established (see [docs/OPERATIONS.md](docs/OPERATIONS.md#status)): real Strava OAuth behavior, manual FIT import, full-length 1080p export and terrain/3D rendering.
- PostgreSQL-backed tests (`TEST_POSTGRES_URL`) skip when the test database is unreachable, so a plain local `make test` may not exercise them; `make test-pg` runs them and CI fails if any is skipped.
- VPS deployment is manual (`workflow_dispatch`); there is no automatic deployment on merge.
- CI only runs `terraform fmt -check` and `terraform validate` for the AWS Terraform; it never plans or applies it.

## License

MIT, see [LICENSE](LICENSE).
