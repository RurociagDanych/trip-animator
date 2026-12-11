# Operations

> Purpose: Explain how to set up, run, integrate and maintain a self-hosted Trip Animator deployment.
> Audience: operators
> Last reviewed: 2026-12-08

Sections:

- Status
- Local development setup
- Strava OAuth2 setup
- Docker Compose deployment
- Weather Sync
- Quotas, scaling, and VPS backups
- Marked Trails build in Airflow (under Apache Airflow 3 Orchestration)
- Gold per user: migration and dbt start-up

Deployment, integration and maintenance notes for self-hosting Trip Animator.

## Status

Active, self-hosted. You operate the application, database, object storage, backups, TLS and any external integrations.

Deployment: the VPS is deployed with the manual GitHub Actions workflow described in [DEPLOY_VPS.md](DEPLOY_VPS.md): it connects over SSH, checks out the requested Git ref, builds the Docker images, starts the Compose stack from `infra/compose.yaml` and verifies the health endpoint.

Exercised in local QA: GPX/TCX ingestion, share/playback, the mobile header, and a five-second 1280×720 flat-mode MP4 render.

Not yet established: real Strava OAuth behavior, manual FIT import, full-length 1080p export, terrain/3D rendering. Render cost and success depend on the host and map-tile availability.

## Local development setup

### Prerequisites
- Python 3.12+ with [`uv`](https://docs.astral.sh/uv/)
- Node.js 24+ with [`pnpm`](https://pnpm.io/) v11
- Docker Engine with the Docker Compose plugin (the bootstrap starts this repo's PostgreSQL service)
- `ffmpeg` and Playwright Chromium are optional; install them only if running the local render worker

### Bootstrap

From the repository root, run:

```bash
make bootstrap
```

This runs `scripts/bootstrap-local.sh`: it creates `.env` from `.env.example` only when `.env` is absent, installs the locked Python and JavaScript dependencies, starts the Compose PostgreSQL service, waits for its health check, and applies Alembic migrations. It does not start the API, web app, object store, or render worker. Review `.env` locally before starting services; do not share it.

Bootstrap is local-only: it refuses `APP_ENV=production`, non-loopback database hosts, URL query/fragment options, and libpq host/service overrides. Existing process variables take precedence over `.env`. Set `POSTGRES_PORT` and the port in `DATABASE_URL` together when the default local PostgreSQL port is occupied.

Create a local user account (or use dev-login when `DEV_AUTH_ENABLED=true` in `APP_ENV=development`):

```bash
uv run python -m trip_api.cli create-user \
  --email rider@example.com \
  --password "correct-horse-battery-staple" \
  --display-name "Alpine Rider"
```

### Start services

Run each in a separate terminal:

```bash
# Terminal 1: FastAPI backend (:8000)
make dev-api

# Terminal 2: Vite React frontend (:5173, proxies /api to :8000)
make dev-web

# Terminal 3 (optional, for MP4 rendering): Render worker
uv run python -c "from trip_worker.runner import run_worker_loop; run_worker_loop()"
```

### Marked Trails local build

The editor's hiking Marked Trails overlay reads a published trail store. To build one locally, run:

```bash
make marked-trails-local
```

The target builds the builder image (osmium, Planetiler and the `trip-marked-trails` CLI), downloads the Geofabrik extract of `MARKED_TRAILS_REGION` (default `europe/andorra`), verifies its md5, and publishes the PMTiles build, the Summit Names file (`summit_names.parquet`) and `current.json` into `.tmp/marked-trails/store`. The tools are capped at one CPU and 3 GB of memory. A second build on the same day gets a numeric suffix (`2026-11-27-2`); `current.json` keeps the previous build id. To build a local `.osm.pbf` instead of downloading, run the image with `build-publish --extract <path>`.

`make dev-web` serves the store at `/tiles/marked-trails/`, and `make dev-api` sets `MARKED_TRAILS_BASE_URL` to that path unless the environment sets it; `.env.example` leaves it empty. With `MARKED_TRAILS_BASE_URL` empty, the editor shows no Marked Trails toggle. With it set but no usable build (no `current.json`, a 403 or 404 answer, or an invalid pointer), the toggles are disabled with a "not published yet" message and no trail layers are added; if the request itself fails (network error, timeout after 10 seconds or a 5xx answer, after two retries), the message says the data could not be loaded. Saved trail types stay in the project and apply once a build is published. Publish a build with `make marked-trails-local` or the cloud build below to enable the toggles. `make test-marked-trails-image` runs the Docker test of the builder image on a committed fixture; `make test` skips it.

### Summit Names

Climb labels come from `summit_names.parquet`, published next to the PMTiles file of a Marked Trails build (see [Summit Names](specs/SPEC_SUMMARY.md#summit-names)). The API, the render worker and the Airflow dbt task read it through one loader in the telemetry package, from `MARKED_TRAILS_BASE_URL` (a root-relative base is resolved against `RENDER_BASE_URL`, as for the API's own `current.json` read).

- **Loading.** A request thread never waits for the network, and adopting a local build never downloads. `current.json` is re-read at most every 10 minutes per process, in one background thread with a 3 s total deadline; a failed read keeps the last pointer. A new file is downloaded in the background, once per build id, with a 120 s total deadline. A verified build already in the cache is adopted from disk only, at start and whenever the pointer cannot be read, so a store that is down does not remove the names and adoption never downloads. A cached file that fails its check is deleted together with its `verified.json`. Without one, readers get no names and do not store their result until a first build is verified. The API starts loading at startup. The Airflow task and the render worker wait for the file they need. A 404 for `current.json` keeps the last good build and logs a warning; a pointer with another `schema_version` gives no names.
- **Checks.** The size and SHA-256 from the pointer (or from a render pin) are checked on every download and every time a cached file is loaded. The pointer size is capped by a 1 GiB limit and never replaces it. A failed download of the current build is retried after 60 s, doubling up to 10 min. A pinned load (render worker, remote dispatch) skips that backoff and makes up to 3 attempts within its 120 s deadline, pausing 1 s and then 2 s. When all fail for any reason other than a missing file (server error, timeout, checksum mismatch), the job attempt fails with "Summit Names data is temporarily unavailable; try the render again" and the job queue retries it as for any other failed attempt. It never renders without names, so no film without names is stored under the hash of the pin. An adopted local build is checked against its own `verified.json`, not the pointer; that relies on build ids never being reused.
- **Cache.** The cache holds at most 3 build files per service; the least recently used one is evicted first and a file in use by this process never is, in the API and in the render worker alike. Processes that share a service folder do not know each other's files in use; that is harmless, because the names are held in memory and a lost file is downloaded again. Folders without a file are removed. Each build folder also holds a small `verified.json` with the size and SHA-256 the file was checked against, which is how a restart finds its newest build without the pointer. TRIP_SUMMIT_NAMES_CACHE_DIR sets it; without it the loader uses `trip-animator/summit-names/<service>` under `XDG_CACHE_HOME` or `~/.cache`, created with mode 0700 and refused when another user owns it. Compose puts one folder per service (`api`, `ingest`, `worker`, `airflow`) on the named volume `summit_names_cache` at `/data/summit-names`, not on tmpfs, so a restart keeps the file. The peak footprint is 3 files plus one temporary download per build downloading at the same moment, per service. The Europe file size is not measured yet; a synthetic file of 400 thousand features is 14.4 MB, so a few hundred MB per service is a safe reservation until it is measured. ECS tasks have no volume for it and use their ephemeral storage.
- **Events cache.** The per-stage events cache records the build id. A stage is recomputed only when its entry is older than the build the process serves (build ids sort by date, then by the same-day number) or has none while a build exists; a newer entry is accepted and never overwritten. Recomputes run once per stage at a time in a process.
- **Server Render.** Quote and enqueue pin the build the editor is served (id, size and SHA-256) in the job spec whenever climb callouts are on, whether or not trail types are selected, and the pin is part of the content hash, so a new build never reuses an older film. The worker loads and verifies the pinned file; when the file is gone from the store (a 404, or a 403, which is what CloudFront answers for a deleted key) it uses the current build and logs a warning; if the current build is still pending after that, the attempt fails as above. A job without a pin (no build existed at enqueue) renders without Summit Names. The render page in the browser needs no network for names; the worker downloads the pinned file before the render starts.
- **dbt.** The Airflow dbt task passes the cached file as the `summit_names_path` var and its build id as `summit_names_build_id`. `fct_climbs` stores the build id per row; an incremental run also renames the stages whose stored id differs, and `mart_stage_geo_context` rebuilds stages whose `passes` changed. When the task can load no build (the pointer or the file cannot be fetched and nothing verified is in the cache) it logs a warning and sets `summit_names_keep_stored`: no stage is renamed or recomputed for that reason, the stored names stay, and stages that were recomputed in that run have no names until the next run with a build. If the incremental run fails in that mode, the task fails and Airflow retries it later; a full-refresh retry would drop the stored names, so it is not used while names are pending. The one exception is a Gold schema version change (see below): it forces a full refresh even while names are pending, and Climbs have no names until the next run with a build. Track points with a NaN coordinate are skipped in staging, as in the Python detection. A gold database from before this change gets the new column on the next run without a manual full refresh.

- **Without data.** Without a base URL, a published build, summit fields in the pointer or a file in the build, Climbs have no Summit Name and nothing fails.

### Remote render on AWS (Lambda and Step Functions)

`infra/terraform/standalone-remote-render` keeps its state in S3 (`backend "s3" {}`, partial configuration, native locking, Terraform 1.10 or newer).

1. One time, create the state bucket with versioning enabled (and default encryption and public access block). There is no lock table; `use_lockfile = true` locks with an S3 object.
2. Copy `backend.hcl.example` to `backend.hcl` in that root (it is gitignored) and set the bucket, key and region.
3. Move the existing local state once: `terraform -chdir=infra/terraform/standalone-remote-render init -migrate-state -backend-config=backend.hcl`. Later `make remote-render-deploy` runs `init -backend-config=$(REMOTE_RENDER_BACKEND_CONFIG)`, which defaults to `backend.hcl`.

Callback secret: when `render_callback_secret` is non-empty, Terraform stores it in an SSM Parameter Store SecureString (AWS-managed `aws/ssm` key, standard tier). The Lambda gets only `RENDER_CALLBACK_SECRET_PARAMETER` (the parameter name) and `RENDER_CALLBACK_SECRET_VERSION` (the parameter version, so a rotation starts new cold starts), and its role may call `ssm:GetParameter` on that one parameter ARN; decryption with the AWS-managed key needs no extra KMS permission. The Lambda reads the secret once per cold start. If the read fails it logs an error and skips the callback without caching the failure; the API still learns the result by polling `describe_execution`. An empty secret creates no parameter, no policy statement and no env var. Set the same value as `RENDER_CALLBACK_SECRET` on the API.

Apply only through `make remote-render-deploy`. A manual `terraform apply` can run the old image code with the new env, and then callbacks are skipped silently.

Step Functions retries `ReportFailure` up to 3 times (2 s, backoff 2.0) on Lambda service errors and `States.TaskFailed`, then fails the execution.

### Marked Trails on AWS

Production serves the trail store from a private S3 bucket behind CloudFront. Both come from `infra/terraform/standalone-remote-render`, the root that deploys the render Lambdas. The bucket must be in `us-east-1` and the root rejects another region, and the Makefile `REMOTE_RENDER_AWS_REGION` defaults to `AWS_REGION` when it is set, otherwise `us-east-1` (`terraform.tfvars.example` and the Terraform default are `us-east-1` too); override it with `make remote-render-deploy REMOTE_RENDER_AWS_REGION=<region>`. The Marked Trails resources are created only when `marked_trails_app_origins` is not empty; without it the deploy is the render stack alone. A cloud build needs these steps, in order:

1. Set `marked_trails_app_origins` (default empty, which creates nothing) in that root's `terraform.tfvars` to the app origins that read the tiles in the browser, for example `["https://trips.example.com"]`. The CloudFront response headers policy answers only those origins, allows `GET` and `HEAD` with `Range`, and exposes `Content-Range`, `ETag` and `Accept-Ranges`. `marked_trails_prefix` (default `marked-trails`) is the key prefix of the store.
2. Review `terraform plan`, then `terraform apply`. Read the outputs: `marked_trails_bucket_name`, `marked_trails_base_url`, `marked_trails_cloudfront_origin` and `marked_trails_publisher_policy_arn`.
3. Set `vps_iam_user_name` in `terraform.tfvars` to the IAM user whose keys are `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in `.env`. Terraform then attaches the render dispatcher policy, `marked_trails_publisher_policy_arn` and, when the builder is enabled, `marked_trails_fargate_launcher_policy_arn` to that user, and removes an attachment when its feature is turned off. The user and its keys stay outside Terraform. Policies that are already attached by hand are adopted with `terraform import`, see [VPS IAM user](#vps-iam-user). It allows get, put, delete and abort-multipart on keys under the prefix and `ListBucket` only with the prefix condition. Existence checks of the CLI list the full key with `MaxKeys` 1 instead of sending a HEAD, so no unprefixed list permission is needed.
4. Add the CloudFront origin (`https://<id>.cloudfront.net`, from `marked_trails_cloudfront_origin`) to the render tile allowlist and to the edge CSP tile origins, keeping the origins that are already there:
   - Lambda renders reach only the hosts of `MAP_TILE_ALLOWLIST`, and PMTiles reads are `Range` requests through the same IP-pinned proxy, so without the host the proxy blocks the trail requests and the film shows no trails: append it to `map_tile_allowlist` in the Terraform tfvars (comma-separated, for example `https://tiles.openfreemap.org,https://<id>.cloudfront.net`), then apply.
   - VPS renders: append it to `MAP_TILE_ALLOWLIST` in `.env`.
   - Edge CSP: append it, space-separated, to `CADDY_TILE_CSP_ORIGINS` in `.env` (read by `infra/Caddyfile` through `infra/compose.yaml`) and recreate the `caddy` service.
5. Set `MARKED_TRAILS_BASE_URL` in `.env` to `marked_trails_base_url` (it already ends in the prefix and serves `current.json`) and recreate the API. When a render with Marked Trails is enqueued or quoted, the API reads `current.json` from this base (one total deadline of 3 s, enforced as 1 s per connect, write and read phase plus a deadline check before the request and between chunks, so a slow store costs at most about 4 s; no redirects, 64 KiB cap; any failure, including a deeply nested pointer, means a render without trails). It keeps the result for 30 s in process memory, so a quote and the enqueue that follows agree. The build id, PMTiles key and data date are pinned in the render job with the base as configured, and the pinned build and the configured base are part of the render reuse hash: a stored render of an older build or of another base, or of a time without trail data, is not reused once a newer build exists (renders without trail types keep their hash). If the pinned file was deleted by then (403 or 404), the render page uses the current build, and without one it renders without trails; the check and the fallback share a 5 s deadline. A root-relative base is for local development only: the render page resolves it against its own origin, and the API resolves it against `RENDER_BASE_URL` only for its own `current.json` read (an invalid `RENDER_BASE_URL` means no pin). A Lambda cannot reach a local origin, so use the https CloudFront base for remote renders.
   - Chunk window: a chunked Lambda render loads the render page once per chunk, so each chunk runs the deleted-file check on its own. If a publication prunes the pinned build while a chunked render is running, the chunks after that point draw the current build and the chunks before it drew the pinned one. The build count limit of two keeps a pinned build available for one publication cycle, which covers a render that is dispatched promptly.
6. Publish with the CLI, selecting the S3 store by environment or flags. Credentials come from the default AWS chain (`AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, or a role), never from flags:

```bash
export MARKED_TRAILS_STORE=s3
export MARKED_TRAILS_S3_BUCKET=<marked_trails_bucket_name>
export MARKED_TRAILS_S3_PREFIX=marked-trails
export AWS_REGION=us-east-1
trip-marked-trails build-publish --region europe/andorra --work-dir /work
```

`MARKED_TRAILS_S3_PREFIX` must equal `marked_trails_prefix`. Build files are uploaded as `application/vnd.pmtiles` (the Summit Names file as `application/vnd.apache.parquet`) with `public, max-age=31536000, immutable`; `current.json` is uploaded as `application/json` with `no-cache, no-store, must-revalidate`. The bucket has no expiration rule: only the publisher deletes builds. Bucket versioning is off, so a deleted or overwritten object cannot be restored from the bucket. CloudFront serves `current.json` with the managed CachingDisabled policy and the builds with CachingOptimized. A key that does not exist answers 403 through CloudFront, not 404, because the bucket policy grants CloudFront only `s3:GetObject` and no `s3:ListBucket`.

### Marked Trails publication policy and rollback

`build-publish` follows one order: check that `current.json` is valid (its `current_build_id` is a build id, `pmtiles_key` is the key of that build, and the object exists), delete every build except the current one, build the new PMTiles and Summit Names files, validate the local files, upload both under `builds/<build id>/`, then overwrite `current.json`. An invalid `current.json` stops the run before anything is deleted. Build ids are never reused: a later build on the same date gets the next numeric suffix above every id in the store and in the pointer. The store never holds more than two builds, the current one and the previous one kept for rollback. Validation requires a non-empty file with at least one Marked Trail relation, at most `--size-budget-bytes` (environment `MARKED_TRAILS_SIZE_BUDGET_BYTES`, default 1073741824, 1 GiB; empty means the default, zero or below is rejected) and, when a current build exists, its size and `marked_trail_count` to be within 20% of the current build. The Summit Names file must be readable and have at least one row, and its row count must be within 20% of the current build's `summit_name_count`; a current build without that field (published before Summit Names) is checked only for a non-empty file. The first build is checked only against the budget and the non-empty checks. The Summit Names file must also have exactly the published columns and no empty `osm_id`, `name`, `kind`, `lat` or `lon`, and `current.json` must carry the Summit Names key, size and checksum all or none (the count may be absent, but a count without the other three is rejected), with a key that belongs to the current build and exists, or the run stops before it deletes anything. After the upload the stored size must equal the local size. A failed build, failed validation or failed upload leaves `current.json` unchanged and the command exits with status 1.

The previous build is deleted when a new build starts, so after a failed run `previous_build_id` in `current.json` can name a build that no longer exists. Rollback is only possible while the previous build is in the store, which is right after a successful run.

To accept a legitimate change of more than 20% in the Summit Names count, or to recover from a bad first Summit Names baseline (for example a partly broken first Europe run), remove `summit_name_count` from `current.json` and keep the other three Summit Names fields: the next run then checks the file only for being non-empty and records its count as the new baseline. The log line `Published build ... Summit Names` and `summit_name_count` in `current.json` show the count for every region; check it after the first build with Summit Names.

To roll back, check that `builds/<previous_build_id>/marked-trails.pmtiles` (and `summit_names.parquet`, when that build has one) exists in the store, then edit `current.json`:

1. Set `current_build_id` to the old `previous_build_id`, and set `pmtiles_key` to `builds/<that build id>/marked-trails.pmtiles` (it must match `current_build_id`, or the next run refuses to prune), `size_bytes`, `sha256`, `osm_data_date` and `marked_trail_count` to that build's values. When that build has a Summit Names file, also set `summit_names_key` (`builds/<that build id>/summit_names.parquet`), `summit_names_size_bytes`, `summit_names_sha256` and `summit_name_count` to its values; when it has none (built before Summit Names), remove those four fields, because readers would otherwise look for a file that is not there.
2. Set `previous_build_id` to the build being rolled back from, or to `null`. Never change or remove `last_build_id`: it is the highest build id ever allocated, and the next build id is allocated above it. Do not set `previous_build_id` to `null` on a pointer that has no `last_build_id` (written by an older version); first set `last_build_id` to the highest build id that existed.
3. Write the file back with `Cache-Control: no-cache`. For an S3 store use `aws s3 cp current.json s3://<marked_trails_bucket_name>/<marked_trails_prefix>/current.json --content-type application/json --cache-control "no-cache, no-store, must-revalidate"`; the content type and cache control are replaced by the upload, so pass both. The next `build-publish` run then deletes every build except the new current one.

### VPS IAM user

The VPS uses one IAM user for every AWS call (render dispatch, Marked Trails publication and the Fargate build). The user and its access keys are created by hand and are not in the Terraform state. Its policy attachments are managed in `infra/terraform/standalone-remote-render/vps_iam_user.tf` when `vps_iam_user_name` is set; with the default empty value Terraform attaches nothing.

To adopt attachments that were made by hand, import each one before the first apply with the variable set (the import ID is the user name and the policy ARN joined by `/`):

```sh
terraform import 'aws_iam_user_policy_attachment.vps["dispatcher"]' "<user>/$(terraform output -raw dispatcher_policy_arn)"
terraform import 'aws_iam_user_policy_attachment.vps["marked_trails_publisher"]' "<user>/$(terraform output -raw marked_trails_publisher_policy_arn)"
terraform import 'aws_iam_user_policy_attachment.vps["marked_trails_launcher"]' "<user>/$(terraform output -raw marked_trails_fargate_launcher_policy_arn)"
```

Then `terraform plan` must show no changes for the attachments.

## Strava OAuth2 setup

1. In your [Strava API Application settings](https://www.strava.com/settings/api), set **Authorization Callback Domain** to:
   - `localhost` for local development or local Docker Compose, or
   - your production domain (e.g., `trips.example.com`).
2. Configure `.env`:
   - `STRAVA_CLIENT_ID=<your-client-id>`
   - `STRAVA_CLIENT_SECRET=<your-client-secret>`
   - `STRAVA_REDIRECT_URI`:
     - Local Vite dev: `http://localhost:5173/strava/callback`
     - Docker Compose (Caddy HTTP): `http://localhost/strava/callback`
     - Production HTTPS: `https://<your-domain>/strava/callback`
   - Optional webhook verification token: `STRAVA_VERIFY_TOKEN=<random-secret>`

> Note: The SPA route `/strava/callback` receives the Strava redirect and invokes `GET /api/v1/strava/callback` using your authenticated session cookie.

## Docker Compose deployment

`infra/compose.yaml` orchestrates PostgreSQL, RustFS (under the service name `minio`), initialization and migrations, the API, ingestion, the render worker, the web app, Caddy, and Airflow.

**Operator step when upgrading:** rename `RENDER_AWS_ACCESS_KEY_ID` to `AWS_ACCESS_KEY_ID`, `RENDER_AWS_SECRET_ACCESS_KEY` to `AWS_SECRET_ACCESS_KEY` and `RENDER_AWS_REGION` or `MARKED_TRAILS_S3_REGION` to `AWS_REGION` (set it to `us-east-1`) in the production `.env` before deploying. The API refuses to start while an old name is set, and so does the Marked Trails publisher for `MARKED_TRAILS_S3_REGION`. The same keys and region now serve the render backend and the Marked Trails publisher.

```bash
# Validate Compose configuration
make compose-config

# Build and launch the full stack
docker compose -f infra/compose.yaml --env-file .env up -d --build
```

For production (`APP_ENV=production`), ensure `.env` overrides all secrets (`POSTGRES_PASSWORD`, `SESSION_SECRET`, `TOKEN_ENCRYPTION_KEY`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `METRICS_TOKEN`), sets `DEV_AUTH_ENABLED=false`, and sets `DOMAIN` + `ALLOWED_ORIGINS` for Caddy automatic TLS.

### Worker GPU rendering

The worker defaults to software WebGL2 using Mesa Lavapipe (`WORKER_CPU_RENDERER=lavapipe`). The worker image includes the driver. For a native Linux worker, install `mesa-vulkan-drivers` on Debian or Ubuntu, or the equivalent Mesa Vulkan package providing a Lavapipe ICD under `/usr/share/vulkan/icd.d`. To use SwiftShader instead, set `WORKER_CPU_RENDERER=swiftshader` in `.env` and restart the native worker or recreate the Compose worker. Look for `Worker CPU renderer:` in the logs.

`WORKER_GPU_ENABLED=true` takes precedence over `WORKER_CPU_RENDERER` and enables hardware WebGL2 through Chromium ANGLE/Vulkan on a compatible Linux host. These settings do not change local browser exports or FFmpeg encoding (`libx264` on the CPU). If Chromium cannot use the requested renderer, the worker reports an error instead of silently switching backends.

For a native worker, set `WORKER_GPU_ENABLED=true` in the repository root `.env` and run the worker as a user with access to the host's Vulkan render device and drivers. For Docker Compose, use a Linux host with a Mesa Vulkan-capable DRM render node, such as a compatible Intel or AMD GPU. Set these values in `.env`:

- `WORKER_GPU_ENABLED=true`
- `WORKER_GPU_DEVICE=/dev/dri/renderD128` (choose the appropriate host render node if different)
- `WORKER_GPU_RENDER_GID` to the numeric group ID printed by `stat -c '%g' /dev/dri/renderD128` (use the same device path as above)

From the repository root, start the stack with the GPU override. If the stack is already running, add `--no-deps worker` to the `up` command to rebuild and recreate only the worker.

```bash
docker compose --env-file .env -f infra/compose.yaml -f infra/compose.worker-gpu.yaml config --quiet
docker compose --env-file .env -f infra/compose.yaml -f infra/compose.worker-gpu.yaml up -d --build
docker compose --env-file .env -f infra/compose.yaml -f infra/compose.worker-gpu.yaml logs worker
```

Submit a server render and look for `Worker GPU renderer:` in the logs. The override grants only the worker access to the selected render node. The standard VPS workflow does not apply it; keep the flag disabled there unless the deployment is configured to pass through a compatible GPU. To return to CPU rendering, set `WORKER_GPU_ENABLED=false`, omit the override and recreate the worker.

### Observability and retention reaper

The optional monitoring stack starts **off**. To enable it locally, start the application first, set `METRICS_TOKEN` in `.env` (recreate the API if you changed the token), and create an owner-readable-only `secrets/grafana_admin_password` file containing a unique password. Set `OBSERVABILITY_ENABLED=true` in `.env` and run `infra/scripts/apply-observability.sh`. The VPS workflow applies this setting after the application health check; monitoring failures do not fail the application deployment. Keep it off on the VPS until the storage budget and safeguards are verified.

Grafana uses the `admin` account on first launch. Open `http://127.0.0.1:3001` locally, or use `ssh -N -L 3001:127.0.0.1:3001 user@vps` before opening the same URL. Prometheus has no published port. The **Trip Animator — API and renders** dashboard shows scrape status, database health, render queue depth, and the age of the oldest queued render measured from job creation. The age is zero when the database confirms the queue is empty. Unavailable queue data is not rendered as zero. Prometheus keeps up to 15 days, with a 1 GB retention target for stored blocks; the WAL and head can use additional space. No history backup or alerts are configured.

The **Trip Animator — internal service health** dashboard probes Caddy and the web service for the React application shell, RustFS for readiness, and Airflow for scheduler, DAG processor, and metadata database health. A failed probe is `0`; an unavailable exporter or stale sample is unknown (no data). These probes do not verify public DNS/TLS, editor startup, or DAG run outcomes. The probe exporter has no published port.

The same dashboard shows free bytes on the filesystem backing default local Docker volumes. It reads a dedicated empty volume, without access to application data, the Docker socket, or host mounts. This is a VPS disk headroom signal, not a storage cap; it does not measure volumes placed on separate filesystems.

The **Trip Animator — ingest queue** dashboard shows the number of persisted jobs in `queued` status and the age of the oldest one since creation. Running and completed jobs are excluded. A confirmed empty queue reports zero; stale or unavailable measurements are not shown as zero.

The **Trip Animator — API HTTP** dashboard shows 4xx/5xx responses per second and p95 time to response headers by route template, over a five-minute window. Requests without a matched route are grouped as `unmatched`; scrapes of `/metrics` are excluded. Client-side failures and errors after response headers (such as interrupted streams) are not measured. The dashboard needs multiple scrapes and does not replace missing data with zero.

The optional **Synthetic editor startup** panel uses a dedicated verified non-admin account and a private project owned by that account. Provision both once and leave project sharing off. Save a JSON object with `email`, `password`, `project_id`, and `project_title` in `secrets/editor_probe.json` beside `.env`. Keep the host `secrets/` directory private (`0700`); give the file read access to container GID `10001` (for example, group `10001` and mode `0440` with standard Docker UID/GID mapping). Compose bind-mounts the file, preserving its host permissions. Apply monitoring again after creating, changing, or removing the file. Without it the probe stops and its panel shows no data. The probe uses the worker image for Chromium, without starting a render worker or mounting application volumes. In production, set `EDITOR_PROBE_ORIGIN` to the application's bare HTTPS origin. The probe connects to Caddy over the Compose edge and still verifies its certificate. The local HTTP default is `http://caddy`. The probe signs in and out normally, which creates the usual auth audit events. It does not edit the project or retain screenshots or traces.

Set `OBSERVABILITY_ENABLED=false` and rerun the same script to stop only monitoring and retain its data. Do not use `--remove-orphans` with the base file alone when monitoring is enabled: include `-f infra/compose.observability.yaml` so Compose recognizes its containers.

In Grafana Explore, select **Trip Loki**. Alloy collects stdout/stderr logs from application containers (`api`, `worker`, `ingest`, `web`, `caddy`, `airflow`, `postgres`, `minio`) over a read-only Docker socket (`source="container"`), scoped to the Compose project and excluding monitoring containers to avoid feedback loops. It also receives reviewed operational UDP events on ports `1514` (`api`), `1515` (`worker`), and `1516` (`ingest`) (`source="operational"`), including startup and five-minute heartbeats so labels stay populated even on quiet deployments. Alloy promotes only low-cardinality labels (`service`, `source`, `stream`, `level`, and `event`) and keeps `job_id`, `route`, `status`, and `outcome` inside the JSON body. Use `{service="api"} | json` to inspect API server errors by route template, `{service="worker"} | json | job_id="…"` to trace a render attempt, `{service="ingest"}` for Strava ingest runs, or `{source="container",level="error"}` for container errors. The internal UDP transport is best effort: missing events do not imply success. Loki retains logs for seven days and rate-limits ingestion (`1 MB/s`, `4 MB` burst), which is not a hard disk quota.

- **Liveness**: `GET /health` → `200 {"status":"ok","service":"trip-api","env":"..."}`
- **Readiness**: `GET /ready` → `200` when `SELECT 1` succeeds against PostgreSQL, `503` otherwise
- **Metrics**: `GET /metrics` (internal `api:8000/metrics`, blocked at Caddy edge, Bearer-gated by `METRICS_TOKEN`, zero PII)
- **Retention Reaper**: Prunes expired `sessions`, expired `oauth_states`, stale `rate_limits`, and terminal `render_jobs` + ObjectStore `.mp4`/`.webp` artifacts past `RENDER_RETENTION_DAYS` (default `7`):

```bash
# Dry-run preview
uv run python -m trip_api.cli reap --dry-run --json

# Execute prune
uv run python -m trip_api.cli reap
```

In Docker Compose, the `ingest` service runs periodic retention reaping every hour (`--reap-interval-s 3600`). You can also trigger an immediate pass manually:

```bash
docker compose -f infra/compose.yaml exec -T api python -m trip_api.cli reap
```

## Weather Sync

Weather Sync fills a shared hourly weather cache for a project's stages from the Visual Crossing Timeline API. The ingest worker (`process-ingest-jobs --loop`) runs it, in the same loop as Strava ingest.

- **Key**: set `VISUAL_CROSSING_API_KEY` for the API and the ingest worker. An empty key disables the feature: the start endpoint answers 409 and `GET /weather-sync` reports `weather_available: false`. The key is sent in the request query string, so it is redacted from httpx log records and never appears in errors, audit events or API responses.
- **Cost**: one request fetches the hourly timeline of one cache cell and one UTC day and bills 24 records. Cells are 0.25 degrees (about 28 km north-south, less east-west: about 18 km at 49.5 N) and are shared by all users. A fetch stores the hours of that day that the cache lacks and that have ended, so forecast hours are never cached; an hour the provider leaves out is stored as an empty row (served to clients as no value, shown as `--`) once it ended at least 6 hours before the fetch, and a younger one stays uncached. A day with an uncached sample hour that has ended is fetched, and billed, again as a whole. A stage with such an hour is reported as `needs_sync`, so the editor starts a sync for it, and so is a stage whose hours are cached only under another method tag. Days that lack only hours that have not ended are not fetched. A stage's final endpoint hour is not sampled when it is the only sample of its UTC day, so it does not bill an extra day. A three-day hiking trip crosses 5 to 6 cell-days, so its first sync costs 120 to 144 records, and a paid Metered plan is advised for production. Stages longer than 336 hours and stages without timestamps or GPS are skipped.
- **Cache method tag**: every cache row carries the method that wrote it in its `provider` column (currently `visualcrossing-hourly-v1`). Readers use only rows with the current tag, and a fetched day replaces the rows of that cell and day that carry another tag. A change of provider method, or of the cell size, needs a new tag or a purge of `weather_cache`, because rows at coinciding keys would otherwise be reused. Rows with another tag are ignored and an operator can delete them. Stages whose rows carry the old tag `visualcrossing` are `needs_sync` and are fetched again by the next sync, which the editor starts when the owner opens it; until then shares and new server renders of those stages show no weather. To save those billed records, an operator can retag the rows once, only when all of them came from the hourly timeline: `UPDATE weather_cache SET provider = 'visualcrossing-hourly-v1' WHERE provider = 'visualcrossing' AND hour_utc + interval '1 hour' <= fetched_at;`. The extra condition leaves out forecast hours that were stored before they ended. The statement is optional.
- **Cache check**: a complete cell-day has 24 rows, so cell-days with fewer rows show leftovers or an unfinished day: `SELECT lat_cell, lon_cell, date_trunc('day', hour_utc) AS day, count(*) FROM weather_cache GROUP BY 1, 2, 3 HAVING count(*) < 24;`. Days first fetched on their own day also show up and are not a problem; only rows with an old tag are leftovers. To list rows with another tag: `SELECT provider, count(*) FROM weather_cache GROUP BY 1;`.
- **Free quota**: the free plan has a daily record limit set by Visual Crossing; see your account page for the current value. Visual Crossing answers every exhausted limit with HTTP 429, and only that status makes a sync fail with `quota_exhausted`. A new sync after the limit resets fetches only the cell days missing from the cache.
- **Error codes**: `quota_exhausted` means HTTP 429 from the provider. `provider_error` means any other provider failure (other 4xx or 5xx status, network error, response without hourly records), a missing key at run time, a provider whose cache tag differs from the tag the readers use (a code error; the worker log names both tags), or a sync that used up its attempts.
- **Time budget**: one loop iteration spends at most `WEATHER_SYNC_BUDGET_S` seconds (default 20) on weather work. A longer sync is put back in the queue and resumes at the next poll from the cache, so Strava ingest is not blocked. One provider request (one cell and day) is the unit of work and can overrun the budget by up to its 10 second timeout, and reading one stage's Silver file for its plan has no timeout.
- **Attempts and leases**: a running sync holds a 180 second lease that each stored result renews. If the worker dies, the sync is claimed again after the lease expires. A claim that ends in a yield is refunded; claims lost to a crash or an unexpected error count, and once three claims have used up their attempts the next claim ends the sync with `provider_error`. Every write of a claimed sync carries a claim token, so a worker that lost its lease stops without touching the job.
- **Stored plan**: the sync stores each stage's hourly cells with a fingerprint of the Silver object key, ETL version, trims, whether the stage has timestamps and the cell size. `GET /weather` reads only these rows and the cache, never Silver. A stage whose fingerprint changed (for example after a trim edit) is reported as `needs_sync` until the next sync, and so is a stage with a planned hour that has ended and has no cache row of the current tag.
- **Films and shared playback**: when a render is quoted or enqueued with an enabled Statistics Panel that shows a weather metric, the API reads the stored plan rows and the cache (no Silver, no provider call); a quote uses the result only for the reuse hash and stores nothing, and an enqueue stores it in the render job spec under `activity_weather_pin`. Later syncs do not change a queued film. Such an enqueue is rejected with 409 while the project's Weather Sync is queued or running (the quote stays allowed), and with 422 when the pinned weather would exceed 5000 hourly samples (about 1.2 MB of JSON). The Render Bundle and the local worker manifest carry the pin as `activity_weather`, and the render page makes no weather request. The pinned weather is part of the render reuse hash only for such specs; other renders keep their hash. `GET /api/v1/share/{slug}/weather` serves the same stored weather to shared playback behind the share checks and the share rate limit, and answers 404 when no enabled panel of the shared project uses a weather metric.
- **Not covered**: the cache and finished sync jobs are never pruned.

## Quotas, scaling, and VPS backups

- **Per-user quotas** (configured in `.env`): `MAX_PROJECTS_PER_USER=25`, `MAX_STAGES_PER_PROJECT=30`, `MAX_ACTIVE_RENDERS_PER_USER=1` (alongside `MAX_PHOTOS_PER_PROJECT=100`).
- **Server Render caps**: `SERVER_RENDER_MAX_DURATION_S=120.0`, `SERVER_RENDER_MAX_FPS_LOCAL=30`, and `SERVER_RENDER_MAX_FPS_REMOTE=60`. Local browser export remains uncapped by these server limits.
- **AWS Lambda concurrency ceiling**: `RENDER_REMOTE_MAX_INFLIGHT=3` throttles the remote outbox dispatcher across API workers. Pair this with `reserved_concurrent_executions = 24` (`3 x 8`) in `infra/terraform/standalone-remote-render/terraform.tfvars`.
  Accounts with a low Lambda concurrency quota must set `reserved_concurrent_executions = -1` or request a quota increase, because AWS keeps at least 100 unreserved executions.
- **Multi-worker API & SSE scaling**: `UVICORN_WORKERS=2` (default in `infra/compose.yaml`) runs multiple FastAPI workers safely behind Caddy. Open render SSE streams share one in-process PostgreSQL `LISTEN render_job_events` connection per API worker.
- **PostgreSQL backups**: Schedule `scripts/backup-vps.sh` via host cron or systemd timer to capture `pg_dump --format=custom` archives, prune local files older than `BACKUP_RETENTION_DAYS` (default `14`), and optionally sync to S3/R2/B2 via `BACKUP_S3_URI` (and optional `BACKUP_S3_ENDPOINT_URL`):

```bash
# Dry-run check
./scripts/backup-vps.sh --dry-run

# Run backup immediately
BACKUP_DIR=/var/backups/trip-animator BACKUP_RETENTION_DAYS=14 ./scripts/backup-vps.sh
```

Verify backups periodically by restoring into a scratch PostgreSQL instance with `pg_restore --clean --if-exists`.

### Apache Airflow 3 Orchestration

Airflow is included in the default Compose stack and required for Strava Vault synchronization. Library browsing and GPX import do not depend on Airflow; sync requests remain queued while it is unavailable. `airflow/pyproject.toml` is a standalone project, and `airflow-init` provisions a dedicated PostgreSQL database (`${AIRFLOW_DB:-airflow}`) to avoid `alembic_version` collisions. The UI is exposed on loopback `127.0.0.1:${AIRFLOW_PORT:-8081}` (`read_only: true`, UID `10001`).

- `trip_dbt_gold_pipeline` (`* * * * *`): Builds one Gold DuckDB per user, right after that user's stage Silver changes. Every minute one planner task compares each user's Gold Input Fingerprint (project id, stage id and Silver object key of every stage with Silver, plus `gold_schema_version`) with the one stored in `gold_build_state` at the last build, and starts one mapped build per user whose fingerprint differs, at most 4 per run (users whose Silver really changed first, then users never built, after a schema version bump or left without Silver), then the users whose last build is older than 24 h, at most 2 of those per run. Each mapped task lists only that user's stages from PostgreSQL, stages their Silver GeoParquet locally, runs `dbt-duckdb`, validates the candidate (schema version and the user's stage count), atomically swaps it into `GOLD_OUTPUT_DIR/users/{user_id}/trip_analytics.duckdb`, and publishes it to `gold/users/{user_id}/trip_analytics.duckdb` (S3 backend). Publishing happens on any S3 backend, including MinIO in compose, although the compose API reads the shared volume. A run with nothing to build costs one task process, one aggregate query over all stage rows, one select of the `gold_build_state` rows, one select of the user ids (orphan directory sweep) and one S3 HEAD for the legacy shared Gold file. That HEAD runs every minute once every user has been built, because the planner does not remember that the legacy file is already gone.
  - **What triggers a build.** Any change of stage Silver: new stage, upload, trim, split, replay, library copy, stage or project delete. Gold is then current within about two minutes: up to 60 s until the next planner run, then the build. Only stage Silver counts: a Strava sync or webhook import that creates no stage (the usual case: it writes only Library activities) changes no Gold input and triggers no build. Stage Silver objects are never rewritten in place, so the stage Silver key identifies the content.
  - **Debounce.** At most one build per user runs at a time (the per-user lease in `gold_build_state` and the advisory lock). A change during a build leaves the stored fingerprint behind, so the next run starts exactly one follow-up build. There is no quiet period: a bulk import that commits stages over N minutes can produce up to N incremental builds for that user, each about 5 s of dbt start-up plus staging of the new Silver.
  - **Failures.** The attempt is recorded when a build starts, so a build killed by a timeout counts as failed, and it holds a lease of the 45 minute task timeout, so a build that is still running is not planned again. When a build fails with a caught exception the lease is replaced by the backoff counted from the failure. After the n-th consecutive failure the user waits `min(2^n, 60)` minutes before the next attempt (2, 4, 8, 16, 32, 60), and a Silver change during that wait does not skip it. Airflow task retries are off. A build that is still running does not block other users: up to two DAG runs overlap (`max_active_runs=2`), so a 30-minute full refresh does not delay the follow-up builds of other users. A task that waited for a slot while another run built the same user re-reads the state row under the lock and skips with `not_due` (backoff or lease still running) or `up_to_date` (same fingerprint, built less than 24 h ago) instead of building again. A build that skipped a stage because its Silver object is missing under an unchanged key publishes what it has, keeps the stored fingerprint, sets `built_at` (a Gold exists, so the legacy removal is not held back) and records `last_error_class = SilverMissing`, so the user is retried after the same backoff.
  - **No Silver left.** A user with a state row and no stage Silver (deleted last stage or project) is planned once: the build task removes that user's Gold files and objects. The state row is removed only when the user has no fingerprint at all. A user whose remaining stages all have blank Silver keys still has a fingerprint, so the row stays and is marked as built; the planner then leaves the user alone until a stage changes.
  - **Runbook (SQL on the application database).** Force one user: `DELETE FROM gold_build_state WHERE user_id = '<uuid>';`. Force every user: `UPDATE gold_build_state SET built_input_fingerprint = NULL;` (they rebuild 4 per minute). Clear a backoff: `UPDATE gold_build_state SET next_attempt_at = NULL, consecutive_failures = 0 WHERE user_id = '<uuid>';`. Inspect failures: `SELECT user_id, consecutive_failures, last_error_class, next_attempt_at FROM gold_build_state WHERE consecutive_failures > 0;` (`last_error_class` is the exception class name only; the message is in the task log).
  - **Deploys unpause it.** The DAG is created unpaused, and every VPS deploy runs `airflow dags unpause trip_dbt_gold_pipeline` after the health check (retried, never fails the deploy). A deliberate pause therefore has to be repeated after each deploy. On Terraform the DAG does not run; the `dbt` ECS task builds every user daily and records the same state.
  - **Isolation.** A failed build of one user never touches another user's file or object; the other mapped tasks still run. Publishing validates the local file, uploads it as `gold/users/{user_id}/candidates/{build_id}.duckdb`, copies it server-side onto the canonical key and always deletes the candidate. `GOLD_OUTPUT_DIR/users/{user_id}/` also holds that user's Silver cache and manifest.
  - **Parallelism.** Up to two DAG runs overlap (`max_active_runs=2`) and the mapped task has `max_active_tis_per_dag=2`, a cap per DAG rather than per run, so at most two users build at once across overlapping runs. The overlap and the per-DAG cap are a decision of the controller after a heavy review (a build that hits the task timeout would otherwise block the DAG for most of every hour); they replace the earlier single-run design. The VPS has 8 GB and one dbt-duckdb build can use about 1-2 GB, so two builds leave room for the rest of the stack. A task-level cap needs no Airflow pool to be created by hand. Each build also takes a PostgreSQL session advisory lock keyed on the user id, on its own connection with no open transaction while dbt and S3 run; a user whose lock is held elsewhere is skipped with a log line.
  - **Account deletion.** The API deletes the `gold/users/{user_id}/` prefix next to the Silver sweep after the account is committed as deleted. That sweep is best effort: a failure is logged and nothing sweeps `gold/users/` in S3 later, so a missed prefix is removed by hand (`aws s3 rm --recursive s3://<bucket>/gold/users/{user_id}/`). With the S3 backend and a writable Gold directory the API also removes its own local copy of that user, after the commit and also best effort; other API replicas keep their copy until they are replaced, and nothing can open it because a deleted user cannot authenticate. A build that finishes after the account is gone removes the files it just published, and every run of the Airflow DAG removes `GOLD_OUTPUT_DIR/users/` directories of users that no longer exist (it removes nothing when the users table is empty and ignores directory names that are not UUIDs), so pausing the DAG also stops that sweep. A build that fails or is retried after the account is gone removes the user's Gold as well.
  - **Full refresh fallback.** The task runs one full refresh instead of the incremental build only when the seeded `trip_analytics.duckdb` cannot be opened, or when dbt reports schema drift between the stored tables and the models (a Binder or Catalog error in a model or a test, for example after a model gains a column). Both cases log a warning with the cause. A failing data test, any other model error and a dbt failure before any node ran (for example a compile error) fail the task and are not retried with a full refresh; the log names the failing nodes. Other errors DuckDB raises for a stored schema, such as a Conversion Error after a column type change, fail the task as well. To force a full refresh for one user by hand, delete that user's local `trip_analytics.duckdb` under `GOLD_OUTPUT_DIR/users/{user_id}/` and the `gold/users/{user_id}/trip_analytics.duckdb` object in the S3 bucket, then force the rebuild with `DELETE FROM gold_build_state WHERE user_id = '<uuid>';`. Without that, the unchanged fingerprint means the planner starts no build for up to 24 h. While no Summit Names build can be loaded, the fallback is not used (see Summit Names above).
  - **Gold schema version.** dbt writes the one-row table `gold_schema_info` (`schema_version`, `built_at`) from the dbt var `gold_schema_version` in `dbt/dbt_project.yml`; bump it whenever a mart changes shape. When a user's seeded database has no `gold_schema_info` or a different version, that user's build runs a full refresh even while Summit Names are pending, and the candidate is rejected before the swap unless its version equals the var. The API (`GOLD_SCHEMA_MIN_VERSION` in `apps/api/src/trip_api/gold_schema.py`) accepts any version at or above its minimum; for a missing table or a lower version the Gold-backed analytics endpoints return their Gold-unavailable result and log one warning per path and version. Incremental runs skip unchanged stages, so a Gold database built before a mart change keeps its old rows until that full refresh: the next planner runs rebuild every user automatically, 4 per minute, with a full refresh each, and until a user's build finishes that user's Gold-backed analytics stay unavailable.
- `trip_strava_incremental_sync` (`* * * * *`): Drains the durable Vault queue in bounded batches (manual syncs, Login Syncs, Daily Syncs, historical backfills, rate-limited retries, webhooks, and one-time track enrichment), verifies a bounded batch of library tracks that lack a stored reuse verification (see below), and schedules a rolling Daily Sync once per 24 hours after each user's last completed sync (or 24 hours after a failed incremental sync; failed incomplete backfills still wait for manual retry). Configurable via `STRAVA_DAILY_SYNC_INTERVAL_S`, `STRAVA_LOGIN_SYNC_COOLDOWN_S`, `STRAVA_MANUAL_SYNC_LIMIT`, and `STRAVA_MANUAL_SYNC_WINDOW_S`. Activities without GPS are retained; synchronization does not create projects or stages, and tokens are not placed in XCom.
- `trip_platform_maintenance_and_audit` (`0 3 * * *`): Executes `reap_expired`, reconciles PostgreSQL `Stage`/`VaultActivity`/`RenderJob` records against `ObjectStore` (deleting unreferenced Silver GeoParquet orphans older than 24 h by default while preserving `bronze/` and `outputs/` unless `delete_orphans=true`). Deletion is skipped when any referenced object is missing, and the run fails without deleting when there are no references at all or when the orphans exceed 1000 objects (`orphan_sweep_max_objects`, minimum 1, raise it to clear a one-off backlog) or, from 20 eligible orphans upward, 50% of the listed Silver GeoParquet objects. `orphan_min_age_hours` must be at least 1 when Silver orphans are deleted, and validates Silver GeoParquet schemas and metadata.
- `trip_marked_trails_build` (no schedule): Builds and publishes the Marked Trails PMTiles and the Summit Names file; see [Marked Trails build in Airflow](#marked-trails-build-in-airflow).
- **Reuse verification backfill** (inside `trip_strava_incremental_sync`, last step): each run verifies up to `REUSE_BACKFILL_BATCH_SIZE` (default 100) Activity Library tracks that have GPS, artifacts and no stored reuse verification, within `REUSE_BACKFILL_BUDGET_S` (default 20 s), reading objects with no database transaction open and storing the outcome in a short transaction afterwards. New tracks are marked at write time, so only older rows are picked up; at about 0.18 s per row a library of 1500 tracks needs about 15 runs. The task result carries `reuse_backfill_verified` and `reuse_backfill_failed`. A failed row records `reuse_verify_failed_at` and is not retried for an hour; `reuse_backfill_verified` staying at 0 while rows lack a verification points at the object store or at damaged originals. An object store error ends the run without recording failures.

```bash
# Start the stack, including required Strava sync orchestration
make airflow-up

# Run Airflow DAG integrity + pure-Python task tests
make test-airflow
make lint-airflow
```

#### Marked Trails build in Airflow

`trip_marked_trails_build` refreshes the Marked Trails data. It never starts on its own (no schedule, `catchup=False`), allows one active run (`max_active_runs=1`) and has one task, `build_and_publish`, in the Airflow pool `marked_trails_build` with one slot. `airflow-init` creates the pool on every start with `airflow pools set`, which updates an existing pool, so no manual step is needed. On the `local` backend the task runs the `trip-marked-trails build-publish` command in process; Airflow has no Docker socket. The `fargate` backend is described at the end of this section. The Airflow image installs `osmium-tool` and `openjdk-25-jre-headless` from Debian and compiles the Planetiler profile in its own build stage from the same digest-pinned Planetiler image as the builder image (`infra/docker/Dockerfile.marked-trails-builder`), so `docker compose up -d --build` needs no other image; a test keeps the two digests equal. The Debian osmium (1.18) can differ from the builder image's (1.19) by a minor version. The image build runs `osmium --version`, `java -version` and `prlimit --version`, so a broken toolchain fails the build.

Prerequisites on the host:

- Set `MARKED_TRAILS_STORE=s3`, `MARKED_TRAILS_S3_BUCKET` and `MARKED_TRAILS_S3_PREFIX` in `.env`. The publisher uses the same `AWS_REGION`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` as the render backend; the IAM user needs the publisher policy from [Marked Trails on AWS](#marked-trails-on-aws) as well as the render policy. Like the render keys, they reach every service that loads `.env`. The CLI passes them explicitly to the trail store client. The RustFS and MinIO clients never use them: those get `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY` explicitly. With both empty the default AWS chain applies; setting only one is an error. The Airflow container mounts no local store, so production uses `s3`.
- On the `local` backend (the default), keep at least 24 GiB free for the Docker volume `marked_trails_work`, mounted at `/work/marked-trails`. Airflow's root filesystem is read-only and `/tmp` is a 512 MB tmpfs, so the build writes only to that volume. The largest extract is France at about 5.1 GB (Germany is 4.9 GB, Poland 2.1 GB); with the filtered and merged files, the Planetiler working files and the PMTiles output (0.8 to 1.6 GB before the zoom cuts) the estimated peak of a Europe build is 17 to 19 GB and the worst case about 25 GB; this is an estimate, not a measurement. The CLI checks the free space of the volume first on both backends and fails under 24 GiB before it downloads anything (`--min-free-bytes` or `MARKED_TRAILS_MIN_FREE_BYTES`), and it logs the free space and the work directory size after each stage, so the task log shows how close a run came. The 35.6 GB Europe extract is never downloaded: Geofabrik lists the countries of Europe and each is downloaded, filtered and deleted before the next. While an extract is on disk a second `osmium tags-filter` keeps its named peak, saddle and pass nodes and `osmium export` writes them as GeoJSON text sequence (about 220 bytes per feature in the Andorra fixture) before the rows go to a small Parquet file; both intermediate files are deleted at once. The extra peak is far below 0.1 GB for any country (an estimate from the taginfo counts of about 1.2 million such features worldwide, not a measurement), so the 24 GiB threshold and the estimates above do not change.

To run it, unpause the DAG once (new DAGs start paused), then trigger it from the Airflow UI with the parameter `region`, or from the host:

```bash
docker compose -f infra/compose.yaml --env-file .env exec airflow airflow dags unpause trip_marked_trails_build
docker compose -f infra/compose.yaml --env-file .env exec airflow airflow dags trigger trip_marked_trails_build --conf '{"region": "europe"}'
```

`region` defaults to `europe`. Use `europe/andorra` (a region without children) for a quick check of the setup in a few minutes; it is built directly and published like any other build. The parameter accepts only lowercase Geofabrik paths such as `europe` or `europe/germany`.

Expect 2 to 4 hours for Europe plus about 35 to 55 minutes for the Summit Names step; both are estimates, not a measured Europe run. The Poland and Germany measurement gives the first figure. The second comes from the second `osmium tags-filter` and export of the Summit Names step, which took 20 to 32 s on the 350 MB Slovakia extract at one CPU and 3 GiB (three runs, the trail filter 56 to 102 s) and is scaled by size to the 35.6 GB Europe file. Which extracts are built: every child of `europe` in the Geofabrik index except those named in the `special_regions` property of `europe` in that index (`alps`, `britain-and-ireland`, `dach`, `great-britain` at the time of writing), which overlap their neighbours; the list is read from the index on each run. Russia, including Kaliningrad, is not built: Geofabrik files it under `russia`, not under `europe`, and the owner decided against adding it. The build covers exactly the children of `europe` minus those special regions, about 49 extracts.

The extracts are downloaded hours apart and Geofabrik refreshes them daily, so two children can hold different versions of the same relation. The `osmosis_replication_sequence_number` is a counter per region and is not compared. The filtered files are merged with `osmium merge --with-history` and `osmium time-filter` then keeps only the newest version of each object, so each relation appears once with its current members. The `osmosis_replication_timestamp` of every child is logged with the spread between the oldest and the newest; `osm_data_date` in `current.json` is the oldest one, and a spread of more than 2 days only logs a warning and never fails the run. An object deleted between two snapshots can survive from the older extract; this is accepted. The task has an eight hour timeout and no retries, so a failure never silently starts a second multi-hour run. A failed country, a failed download (md5 mismatch) or a failed validation fails the run and leaves `current.json` unchanged; see [publication policy](#marked-trails-publication-policy-and-rollback). For a parent region the scratch files of a failed run are deleted by the run itself, and by the next run if the container was killed.

While it runs the host is busier. On the `local` backend each tool process (osmium, Planetiler) is started under `nice -n 10`, pinned to one CPU with `taskset` and capped at 3 GiB of data memory with `prlimit --data`; Planetiler's heap is limited to 2 GiB and its direct memory to 512 MiB. The `airflow` service has no `--cpus` or `--memory` limit of its own and the unprivileged task cannot create cgroups, so the caps are per process limits; RLIMIT_AS is not used because it would also count the JVM's reserved address space. Each tool also runs under `setpriv --pdeathsig KILL`, so the kernel kills it when the Airflow task process dies and no multi-hour tool is left running. `AIRFLOW__CORE__PARALLELISM` is 3 (it was 2): the build holds one task slot for hours, and with two slots the minutely Strava sync would take the other one, so the minutely Gold DAG and the daily maintenance DAG would wait for the whole build. The editor and the Strava sync still share the other CPU and the 8 GB: expect slower API responses and later Strava syncs during a build, and a downloaded country at 4 to 33 MB/s keeps the network busy. Trigger it when the editor is quiet. If a tool exceeds the memory cap it fails with an allocation error and the run fails. The 3 GiB cap rests on these measurements of data memory (`VmData`, what `prlimit --data` counts) under the cap, with osmium 1.19: `tags-filter` on the 553 MB Switzerland extract peaks at 2105 MiB (2151 MiB without the queue limits), and Planetiler was measured at 2.3 GB. `osmium merge` grows with the number of inputs, 48 to 90 MiB each: 56 inputs of 45 MB ran out of memory at 3071 MiB. So the build merges at most 8 files at a time into intermediate `.osh.pbf` files, merges those the same way, and runs `time-filter` once; merged inputs are deleted at once. Measured with 56 inputs of 45 MB (2.5 GB in total) under the same caps, a batch of 8 peaks at 387 MiB, the final merge of 7 at 346 MiB and `time-filter` at 152 MiB. osmium runs with `OSMIUM_MAX_INPUT_QUEUE_SIZE=2` and `OSMIUM_MAX_OSMDATA_QUEUE_SIZE=2`, because its read-ahead queues are the per-input growth. A full Europe build has not been run, so the largest country extract (France, Germany) under `tags-filter` is the least measured step. Logs of each tool are in the task log; the last line reports the build id, size and Marked Trail count.

#### Marked Trails build on ECS Fargate

With `MARKED_TRAILS_BUILD_BACKEND=fargate` the same DAG starts an ECS Fargate task with the builder image instead of running the CLI in the Airflow container. The task runs `build-publish --region <region> --work-dir /work --cap-resources` and publishes to the S3 store, so the DAG, its trigger, its pool and its single run do not change. The DAG task is a `MarkedTrailsBuildOperator`. It waits for the Fargate task, fails when the container does not exit with status 0 or the task stops without one, and fails with a timeout when the task has not stopped within `MARKED_TRAILS_FARGATE_TIMEOUT_SECONDS` (default 25200, 7 h, below the 8 h `execution_timeout`). The container's stop reason and the CloudWatch log stream (`marked-trails/marked-trails-builder/<task id>`, in the log group `/ecs/<name_prefix>-marked-trails-builder`) are in the error message. Exit code 124 with the ECS stop code `EssentialContainerExited` means the in-container deadline expired; with any other stop code it is reported as an external stop, because the `timeout` of the image (uutils coreutils 0.10.0) also exits 124 when a container stop or `StopTask` terminates it. Exit code 137 means the build was killed with SIGKILL, usually for lack of memory.

Stopping and orphans, from the most to the least common case:

- Airflow kills or times out the task: Airflow calls the operator's `on_kill` from its SIGTERM handler or its timeout, and SIGKILLs the task process 5 s after SIGTERM. `on_kill` calls `ecs:StopTask` once, in a thread, with a 1 s connect and 2 s read timeout and no retries, and the wait loop then ends. A test sends a real SIGTERM to a subprocess and checks that the stop call is made inside the 5 s window. If the stop call itself fails, the task keeps running and the log says so.
- The Airflow process dies without a signal handler running (`kill -9`, host failure): the task keeps running until its in-container deadline. The launcher passes `MARKED_TRAILS_DEADLINE_SECONDS` (the wait timeout plus 15 minutes) and the entrypoint runs the CLI under `timeout`, which sends TERM at the deadline and KILL 60 s later.
- A later run first lists the running tasks that this launcher started (`ecs:ListTasks` filtered by `startedBy` only), confirms their task definition family, stops each one and logs a warning with its ARN. Only one build runs at a time, so every such task is an orphan. A task that stops by itself between the list and the stop is ignored. If the list or a stop call fails for another reason, the run fails before starting a second task.

`RunTask` carries a `clientToken` made from the Airflow task instance id and try number, so a retried call after a lost response does not start a second task. The launcher uses botocore standard retries (`max_attempts` 10 counts retries, so up to 11 attempts per call), waits out throttling, 5xx and connection errors until its own deadline, treats `DescribeTasks` answering `MISSING` as not yet visible for the first 5 minutes, and fails at once on access denied and validation errors.

Set up once, in this order. None of these steps is run by the repository's tests.

1. In `infra/terraform/standalone-remote-render`, set `marked_trails_builder_enabled = true` and `marked_trails_builder_image_tag` in `terraform.tfvars` (see `terraform.tfvars.example`) to the tag you will push, for example the short commit. The tag has no default and Terraform refuses an empty one. The builder needs `marked_trails_app_origins`. Review `terraform plan`, then `terraform apply`. This creates the ECR repository, the ECS cluster, the task definition, the dedicated VPC with two public subnets in different zones, an internet gateway and no NAT gateway, the egress-only security group, the log group with 14 days retention, the task and execution roles and the launcher policy. With the toggle off (the default), nothing of this exists and `make remote-render-deploy` is unchanged.
2. Push the builder image: `MARKED_TRAILS_BUILDER_TAG=<the same tag> make marked-trails-ecr-push`. The target builds `linux/amd64` and pushes to the ECR repository. Tags are immutable, so a new build needs a new tag and a new `marked_trails_builder_image_tag`. ECR keeps the last five images and cannot exempt the pinned one, so apply the new tag before pushing a sixth image after it.
3. With `vps_iam_user_name` set, the apply in step 1 attaches `marked_trails_fargate_launcher_policy_arn` to the VPS IAM user next to the render and publisher policies; see [VPS IAM user](#vps-iam-user).
4. In `.env`, set `MARKED_TRAILS_BUILD_BACKEND=fargate`, `MARKED_TRAILS_FARGATE_CLUSTER`, `MARKED_TRAILS_FARGATE_TASK_DEFINITION`, `MARKED_TRAILS_FARGATE_SUBNETS` and `MARKED_TRAILS_FARGATE_SECURITY_GROUPS` from the outputs `marked_trails_fargate_cluster`, `marked_trails_fargate_task_definition`, `marked_trails_fargate_subnet_ids` and `marked_trails_fargate_security_group_id`. Recreate the Airflow service so it reads the new values: `docker compose -f infra/compose.yaml --env-file .env up -d airflow`.

The run is the same as on the local backend: [trigger the DAG](#marked-trails-build-in-airflow). Europe on Fargate uses the same country-by-country build; the task has 50 GiB of ephemeral storage against an estimated peak of 17 to 19 GB and a worst case of about 25 GB, and the CLI refuses to start with less than 24 GiB (about 25.8 GB) free, which is above the 25 GB worst case estimate.

Memory of the default task, which Terraform checks before it creates the task definition:

| Part | Size |
| --- | --- |
| Task memory (4 vCPUs) | 16 GiB |
| Kept back for the Python CLI and the page cache of Planetiler's feature storage | 3 GiB |
| Tool data cap (`prlimit --data`, `MARKED_TRAILS_TOOL_MEMORY_BYTES`) | 13 GiB |
| Planetiler heap (`-Xmx9216m`), which holds the node location map (3.4 GB for Europe) with in-heap storage | 9 GiB |
| Planetiler direct memory | 1 GiB |
| Allowance for metaspace, code cache, thread stacks and GC structures | 1.5 GiB |
| Spare under the tool cap | 1.5 GiB |

Terraform fails the plan when the memory is not a valid Fargate size for the CPU, when heap plus direct memory plus the allowance exceed the tool cap, or when in-heap node storage (`ram`, the default; `mmap` is the other value) is chosen and the heap is smaller than the node map plus 4 GiB. The CLI repeats the heap and direct memory check against `--tool-memory-bytes`. The same caps are CLI flags of `build-publish`: `--tool-cpus`, `--tool-memory-bytes`, `--planetiler-heap`, `--planetiler-direct-memory`, `--planetiler-nodemap-storage` and `--planetiler-nodemap-type`, or the environment variables `MARKED_TRAILS_TOOL_CPUS`, `MARKED_TRAILS_TOOL_MEMORY_BYTES`, `MARKED_TRAILS_PLANETILER_HEAP`, `MARKED_TRAILS_PLANETILER_DIRECT_MEMORY`, `MARKED_TRAILS_PLANETILER_NODEMAP_STORAGE` and `MARKED_TRAILS_PLANETILER_NODEMAP_TYPE`. Their defaults are the VPS values: 1 CPU, 3 GiB, `-Xmx2g`, 512 MiB and Planetiler's own memory-mapped node map. Asking for more CPUs than the process may use is an error. A value that starts with a dash needs the `=` form on the command line, for example `--planetiler-heap=-Xmx9216m`.

Cost: about 0.24 USD per running hour in us-east-1 (4 vCPU, 16 GB, 30 GB of extra ephemeral storage and one public IPv4 address, at the AWS Price List prices of 2026-11-28), so a 2 to 4 hour Europe run costs about 0.48 to 0.97 USD, and the estimated 35 to 55 minutes of the Summit Names step add about 0.14 to 0.22 USD. Fargate has no free tier. A stopped task is not billed.

Rollback to the VPS: set `MARKED_TRAILS_BUILD_BACKEND` to `local` (or remove its value) in `.env`, recreate the Airflow service, and keep at least 24 GiB free in `marked_trails_work` as described above. The Terraform resources can stay: idle, they cost only the ECR image storage (five images are kept) and the log group; set `marked_trails_builder_enabled = false` and apply to remove them. After any interrupted run check `aws ecs list-tasks --cluster <cluster>`; a task that is still running can be stopped with `aws ecs stop-task --cluster <cluster> --task <task arn> --reason "stopped by operator"`, and the next run stops it by itself.

### Gold per user: migration and dbt start-up

Migration from the shared `trip_analytics.duckdb`:

1. Deploy the release (API and Airflow together). The API reads only `GOLD_OUTPUT_DIR/users/{user_id}/trip_analytics.duckdb` or, on S3, `gold/users/{user_id}/trip_analytics.duckdb`.
2. Let the Gold build run instead of waiting for a schedule. The first run for a user is a full build (no seed exists), which uses the long full-refresh timeout.
   - Compose: nothing to do. The deploy unpauses `trip_dbt_gold_pipeline`, and its first minute runs find every user without a `gold_build_state` row and build them, 4 per minute.
   - Terraform: Airflow does not run there. The build is the `dbt` ECS task (`dbt_task_definition_arn`), which loops over the users itself and by default runs daily (`dbt_schedule_expression`, `cron(30 3 * * ? *)`). Start it once with `aws ecs run-task --cluster <cluster> --task-definition <dbt task definition arn> --launch-type FARGATE --network-configuration ...` using the same subnets and security group as the schedule, and read the result in the task's CloudWatch log.
3. Check the result: one `users/{user_id}/trip_analytics.duckdb` per user under `GOLD_OUTPUT_DIR`, one `gold/users/{user_id}/trip_analytics.duckdb` object per user on S3, and no failed mapped task. A failed user does not affect the others. Compose retries it after its backoff (2 minutes, doubling up to an hour); on Terraform the task exits non-zero and the retry is the next scheduled run (daily by default) or another manual `run-task`.
4. Once every user with stage Silver has a completed build (`built_at` set in `gold_build_state`), the planner deletes the shared `gold/trip_analytics.duckdb` object, the shared local `trip_analytics.duckdb`, leftover `.trip_analytics.duckdb.tmp.*` files and the shared `.silver_cache` in `GOLD_OUTPUT_DIR` (on Terraform, the end of a `dbt` task in which no user failed does the same). It checks again every run and does nothing once they are gone. Until then the shared files stay. The shared object holds the analytics of every former user, so if one user's build fails on every run, delete `gold/trip_analytics.duckdb` by hand once the API runs this release; the API no longer reads it.

Until a user's first per-user build has finished, the API finds no Gold file for that user. `GET /api/v1/analytics/career` still returns its totals, year and activity buckets from PostgreSQL but `countries_visited` is empty, and `GET /api/v1/analytics/heatmap` returns no hex cells; there is no fallback to the shared file. The shared file is no longer read after the deploy.

dbt start-up. Every user build starts its own dbt process, so the fixed cost of one invocation is paid per build. Local fixture measurement (the deterministic CI Silver fixture of `make dbt-build`: one user, two stages, 43 points, dbt-duckdb 1.12 on a development machine; not production data): `dbt ls`, which parses the project and runs nothing, took 3.0 to 3.1 s after a 5.3 s cold first call; a full `dbt build` into a new file took 5.1 s; an incremental `dbt build` with no changed stage took 5.0 to 5.4 s. Method: `time` around each `uv run dbt ...` call with the `--project-dir dbt --profiles-dir dbt --vars` arguments of the CI step, three repetitions, no other load. Of a few seconds per user, most is fixed start-up, so a wave of builds (a schema bump or the first run after this release) costs that much per user, bounded by 4 users per minute and two parallel builds.

Post-deploy step: measure one user with all current data. Pick the user with the most stages, force that user with `DELETE FROM gold_build_state WHERE user_id = '<uuid>';` after deleting its local and S3 Gold file (full build), and force it again with the same SQL once that build has finished (incremental build; the planner starts nothing for an unchanged fingerprint). Record from the Airflow task log the duration of that user's mapped task for the full and for the incremental build, together with the user's stage count and the number of users, in this section.

See [SECURITY.md](../SECURITY.md) before exposing a deployment to a network.
