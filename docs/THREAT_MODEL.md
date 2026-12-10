# Trip Animator — OWASP Threat Model & Security Control Matrix

> Purpose: Map Trip Animator trust boundaries and threats to the implemented security controls.
> Audience: reviewers, contributors
> Last reviewed: 2026-12-10

Sections:

- 1. Trust Boundaries & Crown-Jewel Assets
- 2. Threat Model & Control Matrix
- 3. Additional Surfaces: Asset, Threat, Control, Residual Risk
- 4. Security Verification Checklist (CI & Pre-Release)

This document establishes the security architecture for **Trip Animator**, aligned with the **OWASP Top 10 (2021)** and **OWASP ASVS Level 2** baselines.

---

## 1. Trust Boundaries & Crown-Jewel Assets

| Asset / Boundary | Sensitivity | Exposure | Primary Protection |
| :--- | :--- | :--- | :--- |
| **Session Cookies & Passwords** | Critical | Browser <-> Caddy <-> API | `Argon2id` hashes, HMAC-SHA-256 digests of 256-bit opaque session tokens, cookies marked `HttpOnly`, `SameSite=Lax`, and `Secure` in production, constant-time CSRF |
| **Strava OAuth2 Access/Refresh Tokens** | Critical | Postgres `oauth_connections` | Versioned AEAD (`AES-256-GCM`) with `TOKEN_ENCRYPTION_KEY` + PKCE `S256` + single-use `state` |
| **Raw GPX Uploads & GPS Coordinates** | High (PII / Location) | Upload -> API -> Bronze/Silver | Streaming 25 MiB limit, `defusedxml` isolated subprocess, private coordinate redaction in logs |
| **PostgreSQL 17 & RustFS S3** | High | Internal Docker network and loopback-bound ports | Non-public credentials, least-privilege bucket/schema access |
| **Playwright Render Worker** | High (Untrusted input + network egress) | `worker` container | `page.route()` URL allowlist, private IP/DNS-rebinding filter, `read_only: true`, `cap_drop: ALL`, fixed-argv FFmpeg |
| **Google Sign-In Identity Link** | Critical | Browser <-> Caddy <-> API <-> Google | PKCE, `state`, `nonce`, ID token verification, verified-email rule (TM-11) |
| **Remote Render Callback & AWS Staging Data** | High | Internet -> Caddy -> `/api/v1/internal/render-callbacks`; S3 staging bucket; Step Functions + Lambda | HMAC-SHA-256 signature, staging key validation, least-privilege IAM (TM-12) |
| **Weather Provider Key & Trip Coordinates** | Medium (API key, location) | `api`/`ingest` -> Visual Crossing | Fixed HTTPS endpoint, log redaction, per-user rate limit (TM-13) |
| **Marked Trails Store & Builder Credentials** | High (public dataset integrity, AWS keys) | Airflow -> ECS Fargate -> S3 -> CloudFront | Task role limited to the trail prefix, no-ingress security group (TM-14) |
| **Registration & Render Credits** | High (account integrity, balance) | Browser -> Caddy -> API -> Cloudflare Turnstile | Turnstile, rate limits, hashed single-use vouchers (TM-15) |
| **Docker Daemon (host)** | Critical | `alloy` container with `/var/run/docker.sock` | Opt-in profile, single mount point (TM-16) |

---

## 2. Threat Model & Control Matrix

| Threat ID | Threat Scenario (STRIDE / OWASP) | Attack Vector | Required Mitigation & Verification Control |
| :--- | :--- | :--- | :--- |
| **TM-01** | **Credential Stuffing / Weak Password Storage** (`A07: Identification & Authentication Failures`) | Brute-force login, leaked DB hashes | Hash passwords with **Argon2id** (`argon2-cffi`). Enforce persistent PostgreSQL-backed rate limiting on `/api/v1/auth/login`. Refuse API startup if `DEV_AUTH_ENABLED=true` when `APP_ENV=production` or if `SESSION_SECRET` < 32 bytes. |
| **TM-02** | **Session Hijacking & CSRF** (`A01: Broken Access Control`) | XSS cookie theft, cross-site state-changing form/fetch | Issue 256-bit cryptographically random opaque session tokens; store only their HMAC-SHA-256 digests in `sessions`. Set `HttpOnly`, `SameSite=Lax`, `Path=/`, and `Secure` (production). Require `X-CSRF-Token` header on all non-safe `/api/v1/*` routes verified via `hmac.compare_digest`. |
| **TM-03** | **OAuth2 Authorization Code Interception / Token Leak** (`A02: Cryptographic Failures`, `A07`) | Redirect URI hijacking, CSRF on OAuth callback, DB dump exposing Strava tokens | Strava integration is **import-only** (requires active authenticated session). Enforce **PKCE (`S256`)** and single-use session-bound `state` stored server-side with short TTL. Encrypt Strava access/refresh tokens at rest with versioned **AEAD (`AES-256-GCM`)** bound to user/provider AAD. Support Strava deauthorization webhook + explicit disconnect purge. |
| **TM-04** | **GPX XXE, Billion Laughs & Parser CPU/Memory DoS** (`A03: Injection`, `A05: Security Misconfiguration`) | Malicious `.gpx` containing `<!DOCTYPE>`, `<!ENTITY>`, deep XML nesting (10k levels), or 25 MiB stream stalls | Enforce `25MB` request limit at Caddy edge and streaming 25 MiB cap in FastAPI before buffering. Parse strictly with **`defusedxml`** (forbids DTDs, external entities, and entity expansion) inside an **isolated subprocess with hard 15s wall-clock timeout** and strict caps (depth <= 64, tracks <= 20, segments <= 1,000, points <= 500k/track). Sanitize all multipart/XML parse errors into generic JSON responses (`safeError`) with zero stack/path leaks. |
| **TM-05** | **SSRF & DNS Rebinding via Tile URLs or Browser Rendering** (`A10: Server-Side Request Forgery`) | Crafted style/tile URLs, redirects to cloud metadata (`169.254.169.254`), or internal service probing (`postgres`, `minio`, `api`) from headless Chromium | Enforce explicit outbound allowlists (`https://www.strava.com` for OAuth/API; `MAP_TILE_ALLOWLIST` + internal `RENDER_BASE_URL` for worker). Resolve hostnames and block RFC1918, loopback, link-local, and ULA CIDRs (`10.0.0.0/8`, `127.0.0.0/8`, `169.254.0.0/16`, `172.16.0.0/12`, `192.168.0.0/16`, `::1`, `fc00::/7`, `fe80::/10`) before outbound connections (`httpx` transport hook) and inside Playwright **`page.route()`** (rejecting `file://`, `ws://`, non-allowlisted hosts, and unsafe redirects). |
| **TM-06** | **Command Injection in Video Encoding** (`A03: Injection`) | Crafted project titles, stage labels, or filenames passed to `ffmpeg` / `ffprobe` | Invoke `ffmpeg` and `ffprobe` exclusively via **fixed `argv` lists** (`subprocess.run(..., shell=False)`), reading frames over stdin pipe and writing to UUID-named temp files under `/tmp`. Project/stage titles are never interpolated into shell or `drawtext` filter graphs (HUD rendering happens via escaped React DOM in Chromium). |
| **TM-07** | **Broken Object-Level Auth & Concurrency Races** (`A01: Broken Access Control`, `A04: Insecure Design`) | Accessing another user's project/GPX/MP4, injecting foreign stage UUIDs, duplicate render billing via `Idempotency-Key` | Scope every project, stage, dataset, and render query by `owner_user_id = current_user.id`. Validate `stage_colors` and `stage_transitions` keys strictly against the project's persisted stage IDs. Enforce optimistic locking via `revision` and verify `(owner_user_id, project_id, request_hash)` consistency on `Idempotency-Key` reuse. |
| **TM-08** | **XSS, Clickjacking & Header Downgrade** (`A05: Security Misconfiguration`) | Inline script injection, framing editor in attacker iframe, MIME sniffing | Serve UI and API on the **same origin** via Caddy (`infra/Caddyfile`). Apply strict **CSP** (`default-src 'self'`, explicit `connect-src`/`img-src`/`worker-src` for MapLibre/Deck.gl/OpenFreeMap, `object-src 'none'`, `frame-ancestors 'none'`, `base-uri 'self'`, `form-action 'self'`), `Strict-Transport-Security`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, and `-Server`. |
| **TM-09** | **Container Escape & Root Filesystem Tampering** (`A05`, `A09`) | Exploited Chromium renderer or Python dependency writing to `/usr` or escalating privileges | Run `api`, `worker`, and `web` as **non-root UIDs** (`10001` / `101`) with `read_only: true`, `cap_drop: ["ALL"]`, `no-new-privileges:true`, and bounded `tmpfs` (`/tmp:size=256M` for `api`, `/tmp:size=2G` + `shm_size: 1gb` for `worker`). Pre-install Playwright Chromium and DuckDB `spatial` extension at image build time. |
| **TM-10** | **Data Retention & PII Exhaustion** (`A04`, `A09`) | Orphaned MP4 outputs, expired sessions, unpurged Strava tokens after revocation, raw GPS logs | Run scheduled retention reaper pruning expired `sessions`, expired `render_jobs` output artifacts (`outputs/{jobId}.mp4` & `.webp`), orphaned Bronze/Silver/LOD artifacts after project/stage deletion, and revoked Strava tokens. Redact raw coordinates, secrets, and `Authorization`/cookie headers from structured logs. |

---

## 3. Additional Surfaces: Asset, Threat, Control, Residual Risk

Each entry records the asset, the threat, the control that exists on current `main` (with the file that implements it) and the risk that remains.

### TM-11: Google OIDC Login

- **Asset**: user accounts and the sessions issued after login; the encrypted OIDC state cookie.
- **Threat**: authorization-code interception or replay, forged or substituted ID tokens, a token minted for another client, and account takeover by linking a Google identity to a local account that the Google user does not own.
- **Existing control**:
  - PKCE verifier, `state` and `nonce` live in one AEAD-encrypted (`TOKEN_ENCRYPTION_KEY`), expiring, `HttpOnly`, `SameSite=lax` cookie (`apps/api/src/trip_api/google_oidc.py`, `apps/api/src/trip_api/routers/auth.py`).
  - The ID token must be `RS256`, signed by a key from Google's JWKS, and match `iss`, `aud` (the configured client id), `exp`, `iat` and the stored `nonce`, with `email_verified` true (`_verify_id_token` in `google_oidc.py`). JWKS and token requests go through `validate_outbound_url` with the host allowlist `oauth2.googleapis.com` and `www.googleapis.com` (`Settings.google_auth_allowed_hosts` in `apps/api/src/trip_api/config.py`).
  - A local account with the same email whose email is not verified is not linked (HTTP 409, audit event `auth.google_link_blocked_unverified`, `routers/auth.py`).
  - Half-configured credentials fail startup, and production requires an `https://` redirect URI (`config.py`); the endpoints are rate limited (`rate_limit_google_auth_*`).
  - Tests: `apps/api/tests/test_google_oidc_and_account_delete.py`.
- **Residual risk**: Google is a trusted identity provider; a compromised Google account, or a Google-side email that changes hands, signs in to the matching Trip Animator account. An existing local account with a verified email is linked on first Google login without a second factor or password check (audit event `auth.google_linked`). The JWKS cache is per process and unauthenticated beyond TLS and the host allowlist.

### TM-12: Remote Render on AWS (Step Functions + Lambda) and the HMAC Callback

- **Asset**: render manifests, photos and GPS tracks staged in S3; the output MP4; `RENDER_CALLBACK_SECRET`; the AWS access keys of the VPS IAM user; the AWS bill.
- **Threat**: a forged or replayed callback that completes, fails or redirects a job to attacker-chosen object keys; leak of the callback secret or the IAM keys; staging data exposed; cost run-up through unbounded concurrent executions.
- **Existing control**:
  - `POST /api/v1/internal/render-callbacks` answers 404 while `RENDER_CALLBACK_SECRET` is empty and 401 unless `X-Trip-Signature` equals `sha256=HMAC-SHA256(secret, "{timestamp}." + raw body)` (`hmac.compare_digest`) with `X-Trip-Timestamp` within 300 s (`apps/api/src/trip_api/routers/renders.py`, `packages/telemetry/src/trip_telemetry/render_manifest.py`).
  - Output and thumbnail keys must start with `staging/{job_id}/` and contain no `..` (`_validate_staging_key` in `apps/api/src/trip_api/remote_renders.py`); duplicate terminal callbacks keep the existing output (test `test_duplicate_succeeded_callback_preserves_output_and_chunk_progress`).
  - Production requires a callback secret of at least 32 characters and an `https://` callback base URL, and with `RENDER_BACKEND=aws_sfn_lambda` a state machine ARN, a staging bucket and either both or neither AWS key (`config.py`). The Lambda sends callbacks only to an `https` URL, through the IP-pinned SSRF-guarded client (`apps/worker/src/trip_worker/lambda_handler.py`, `_post_callback_pinned`). Remote error text is stripped of paths and credentials in URLs (`sanitize_remote_error` in `apps/api/src/trip_api/render_backends.py`).
  - Staging bucket: public access blocked, SSE-S3, TLS-only bucket policy, lifecycle expiry; the Lambda role and the API `dispatcher` policy are limited to the `staging/*` prefix and the one state machine; the state machine catches `States.ALL` into `ReportFailure` (`infra/terraform/standalone-remote-render/main.tf`). `RENDER_REMOTE_MAX_INFLIGHT` and `reserved_concurrent_executions` bound parallelism (`apps/api/src/trip_api/remote_renders.py`, `main.tf`).
  - Tests: `apps/api/tests/test_remote_render_backend.py`, `apps/worker/tests/test_worker_lambda_handler.py`.
- **Residual risk**: the signature covers the timestamp and body but there is no nonce, so a captured callback can be replayed for 300 s. A job in a terminal state ignores later failure callbacks (`_mark_remote_failed` in `remote_renders.py`), so the impact is limited to repeated progress updates of a running job. One shared secret signs every job. On current `main` the secret is a plain Lambda environment variable (`RENDER_CALLBACK_SECRET` in `main.tf`), readable with `lambda:GetFunctionConfiguration` and stored in Terraform state. The callback route is reachable through the public Caddy edge; only the signature protects it. The VPS holds long-lived IAM access keys in `.env`. The Lambda runs Chromium with `CHROMIUM_NO_SANDBOX=true` and relies on the Lambda boundary for isolation.

### TM-13: Weather Sync (Visual Crossing)

- **Asset**: `VISUAL_CROSSING_API_KEY`; stage coordinates and dates sent to a third party; the provider quota and cost.
- **Threat**: key leakage through logs, exceptions or URLs; user-controlled outbound requests; one user exhausting the provider quota; cross-user data access.
- **Existing control**:
  - The key stays server side; the endpoint is the constant `https://weather.visualcrossing.com/...` (no user-supplied host), and coordinates are rounded to two decimals in the request URL (`apps/api/src/trip_api/weather_provider.py`).
  - A logging filter masks the `key=` query parameter in `httpx` records, and the provider raises its error outside the `except` block so the exception context cannot carry the URL (`weather_provider.py`).
  - Starting a sync needs a session, CSRF and an owned project, is rate limited per user (`rate_limit_weather_sync_*`) and allows one active job per project through a unique index (`apps/api/src/trip_api/routers/weather.py`, `apps/api/src/trip_api/db.py`). Work runs in the `ingest` worker under `WEATHER_SYNC_BUDGET_S` and stops on provider HTTP 429 (`apps/api/src/trip_api/weather_sync.py`, `apps/api/src/trip_api/cli.py`).
  - Tests: `apps/api/tests/test_weather_provider.py`, `apps/api/tests/test_weather_sync.py`, `apps/api/tests/test_weather_api.py`.
- **Residual risk**: the provider takes the key in the query string, so it appears in the provider's own logs and in any proxy between the API and the provider. The call does not use the DNS-resolving SSRF guard (`validate_outbound_url`) because the URL is fixed. Roughly 1 km coordinates and dates leave the system for every synced stage. Spend is recorded by the cost model (`COST_WEATHER_RECORD_USD`) but not capped per user beyond the rate limit.

### TM-14: Marked Trails Fargate Builder

- **Asset**: the Marked Trails PMTiles, Summit Names file and `current.json` served to every user and render; the publisher and launcher AWS credentials.
- **Threat**: a tampered or malicious build published to the public store; an over-privileged task role or launcher; a hung or runaway task that bills for hours; abuse of the builder network position.
- **Existing control**:
  - The task role is the publisher policy only (write and delete under the trail prefix); the execution role only pulls the image and writes logs; the launcher policy allows `ecs:RunTask` on that task definition and cluster, `DescribeTasks`, `StopTask`, `ListTasks` scoped by cluster, `iam:PassRole` to the two roles for ECS tasks, and log reads (`infra/terraform/standalone-remote-render/marked_trails_builder.tf`).
  - The security group has no ingress and allows egress on 443 and in-VPC DNS only; the ECR repository uses immutable tags and scan on push; the Planetiler and uv base images are pinned by digest (`marked_trails_builder.tf`, `infra/docker/Dockerfile.marked-trails-builder`). The builder exists only when `marked_trails_builder_enabled` is true.
  - The DAG runs one build at a time in the `marked_trails_build` pool, applies a deadline and a timeout, and stops its task on kill (`airflow/src/trip_airflow/marked_trails_fargate.py`, `airflow/dags/trip_marked_trails_build.py`). The publisher records the size and SHA-256 of the PMTiles and Summit Names in `current.json` (`packages/marked-trails/src/trip_marked_trails/publish.py`), and readers verify the Summit Names file against them ([OPERATIONS.md](OPERATIONS.md#summit-names)). The bucket is private behind CloudFront origin access control (`marked_trails.tf`).
  - Tests: `airflow/tests/test_marked_trails_fargate.py`, `packages/marked-trails/tests/test_publish_cli.py`.
- **Residual risk**: the task gets a public IP (`assignPublicIp: ENABLED` in `marked_trails_fargate.py`) and may reach any host on 443 (egress `0.0.0.0/0`, `marked_trails_builder.tf`). The builder image has no `USER` instruction, so the build runs as root inside the Fargate task. OpenStreetMap extracts are untrusted input to osmium and Planetiler. The recorded hashes detect corruption in transit, not a malicious build, because the same credentials write the data and the pointer. The Airflow host holds long-lived publisher and launcher keys in `.env`.

### TM-15: Registration, Cloudflare Turnstile and Vouchers

- **Asset**: account creation integrity and the outgoing email reputation; the render credit balance, which maps to cloud spend.
- **Threat**: bot registrations and verification-mail flooding; account enumeration; brute force of voucher codes; double redemption through concurrent requests; one actor farming credits across accounts.
- **Existing control**:
  - Registration and forgot-password verify the Turnstile token server side before any account work; a missing token returns 400 and an unreachable verifier returns 503 (fail closed). The siteverify URL goes through `validate_outbound_url` with the host `challenges.cloudflare.com`, without redirects (`apps/api/src/trip_api/turnstile.py`, called from `routers/auth.py`). Both Turnstile keys are required together (`config.py`), and Caddy adds the Turnstile origin to the CSP only when `CADDY_TURNSTILE_CSP_ORIGIN` is set (`infra/Caddyfile`).
  - `REGISTRATION_ENABLED` can close registration; production with registration open requires `SMTP_HOST` (`config.py`). Registration is rate limited per IP and per account (`rate_limit_register_*`), and an existing email takes the same path with a dummy Argon2id verification (`routers/auth.py`).
  - Voucher codes are 12 random characters from a 32-symbol alphabet (`secrets.choice`), stored only as SHA-256 hashes, redeemed under a row lock with expiry, revocation, `max_redemptions` and one redemption per user, each with an idempotent ledger entry and an audit event (`apps/api/src/trip_api/credits.py`). Redemption is rate limited per user and per IP (`rate_limit_voucher_redeem_*`, `apps/api/src/trip_api/routers/credits.py`).
  - Tests: `apps/api/tests/test_open_registration.py`, `apps/api/tests/test_render_credits_and_vouchers.py`, `apps/api/tests/test_auth_and_cli.py`.
- **Residual risk**: Turnstile is off when its keys are unset (the development default), and then only the rate limits slow bulk registration. The voucher code has about 60 bits of entropy and the hash is unsalted SHA-256, which is acceptable for random codes but would not protect a weak operator-chosen code. A multi-use voucher shared publicly is redeemable once per account, so credit farming across accounts is limited only by registration controls. Registration and forgot-password are the only Turnstile-protected flows.

### TM-16: Docker Socket Mounted in `alloy`

- **Asset**: the Docker daemon of the host, which means every container, volume and secret on it.
- **Threat**: a vulnerability in Alloy, its log parsing, or its configuration pipeline gives an attacker the Docker API, which allows starting a privileged container and taking over the host.
- **Existing control**:
  - The whole stack is opt-in: every service carries `profiles: [observability]`, and `OBSERVABILITY_ENABLED` is `false` in `.env.example` (`infra/compose.observability.yaml`, `infra/scripts/apply-observability.sh`).
  - `alloy` is the only service that mounts `/var/run/docker.sock`; `disk-metrics` and the other monitoring services do not. It publishes no port, runs the pinned tag `grafana/alloy:v1.22.0` with `no-new-privileges`, sits on the `backend` network and the `observability` network that is `internal: true`, and discovery is filtered to the Compose project and eight named services (`infra/observability/config.alloy`).
- **Residual risk**: high when the profile is on. The `:ro` flag on the mount does not limit the Docker API: it only makes the socket file read-only, and any process that can open the socket can still issue write calls. `alloy` sets no `read_only`, `cap_drop` or `user`, unlike `service-probes`, `editor-probe` and `disk-metrics`. The project and service filter limits what Alloy collects, not what the socket allows. Alloy also listens on UDP 1514 to 1516 for operational events and accepts packets from any container on `backend`. Keep the profile off on hosts that do not need it, and keep the image current.

---

## 4. Security Verification Checklist (CI & Pre-Release)

GPU access is opt-in and expands the worker's trust boundary to the host graphics driver. Use only the selected DRM render node, keep the standard worker hardening in place, and keep host GPU drivers patched. See [worker GPU rendering](OPERATIONS.md#worker-gpu-rendering).

- [x] **Unit & Security Tests (`pytest`)**:
  - XXE payload (`<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>`) rejected cleanly with 4xx.
  - Billion-laughs entity expansion rejected immediately by `defusedxml`.
  - Adversarial nested/huge XML stalls terminated by 15s subprocess timeout without blocking API worker loop.
  - Malformed multipart boundary returns sanitized JSON error (`safeError`) without stack traces.
  - SSRF suite verifies `127.0.0.1`, `169.254.169.254`, `10.0.0.1`, `file:///etc/passwd`, and unapproved domains are blocked in both `httpx` and Playwright `page.route()`.
  - `APP_ENV=production` startup fails closed when `DEV_AUTH_ENABLED=true`, `SESSION_SECRET` < 32 bytes, `TOKEN_ENCRYPTION_KEY` is invalid, default DB/S3 credentials are used, or `ALLOWED_ORIGINS` contains `*`.
- [x] **Static & Quality Gates (CI)**:
  - `ruff check` (including Bandit `S` security rules), `mypy --strict`, `tsc --noEmit`, `eslint`, `dbt parse`, `docker compose config`, and Airflow DAG integrity checks (including AST secret scan).
  - Recommended pre-release supply-chain scans: `pip-audit`, `pnpm audit`, container image scan (`trivy`), and CycloneDX SBOM generation.
