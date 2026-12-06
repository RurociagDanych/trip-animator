from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import logging
import signal
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import select
from trip_telemetry import (
    ParsedTrack,
    build_lod_cache_payload,
    build_silver_dataframe,
    build_stage_events_parquet,
    parse_strava_streams,
    parse_track_with_timeout,
    write_silver_parquet,
)
from trip_telemetry.operational_events import (
    record_ingest_error,
    record_ingest_outcome,
    start_service_heartbeat,
)

from trip_api.config import Settings, get_settings
from trip_api.costs import CostRateCard
from trip_api.credits import (
    create_voucher_record,
    grant_user_credits,
    revoke_voucher_record,
)
from trip_api.db import (
    CreditVoucher,
    Stage,
    User,
    create_db_engine,
    create_session_factory,
)
from trip_api.deps import ensure_utc
from trip_api.ingest import (
    clear_silver_replay_failure,
    count_pending_ingest_jobs,
    process_pending_ingest_jobs,
    record_silver_replay_failure,
    silver_replay_eligible_clause,
)
from trip_api.reaper import build_object_store, reap_expired, run_reap
from trip_api.remote_renders import (
    RemoteRenderCycleReport,
    process_remote_renders_once,
    run_remote_render_loop,
)
from trip_api.render_backends import build_render_backend
from trip_api.security import hash_password
from trip_api.services import (
    build_stage_chart_cache_bytes,
    current_etl_version,
    stage_chart_cache_key,
    stage_lod_cache_key,
    store_stage_events,
)
from trip_api.summit_names import current_summit_names
from trip_api.weather_provider import (
    VisualCrossingProvider,
    WeatherProvider,
    build_weather_provider,
)
from trip_api.weather_sync import process_pending_weather_syncs

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ReplayReport:
    matched_stages: int
    replayed_stages: int
    failed_stages: int
    target_etl_version: int
    dry_run: bool = False


@dataclass(frozen=True, slots=True)
class IngestProcessReport:
    matched_jobs: int
    succeeded_jobs: int
    ignored_jobs: int
    failed_jobs: int
    dry_run: bool = False
    deferred_jobs: int = 0
    vault_syncs_claimed: int = 0
    vault_syncs_completed: int = 0
    vault_syncs_rate_limited: int = 0
    vault_syncs_failed: int = 0


def create_user(
    *,
    email: str,
    password: str,
    display_name: str = "",
    database_url: str | None = None,
) -> User:
    normalized_email = email.strip().lower()
    if "@" not in normalized_email or len(normalized_email) > 320:
        raise ValueError("Invalid email address")

    pw_hash = hash_password(password)
    cfg = get_settings() if database_url is None else None
    resolved_url = database_url or (cfg.database_url if cfg is not None else "")
    engine = create_db_engine(resolved_url, settings=cfg)
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as db:
            existing = db.scalar(select(User).where(User.email == normalized_email))
            if existing is not None:
                raise ValueError(f"User with email {normalized_email!r} already exists")
            user = User(
                email=normalized_email,
                display_name=(display_name.strip() or normalized_email.split("@", 1)[0])[:120],
                password_hash=pw_hash,
                is_active=True,
                email_verified_at=datetime.now(UTC),
            )
            db.add(user)
            db.commit()
            db.refresh(user)
            return user
    finally:
        engine.dispose()


def _parse_bronze_for_replay(stage: Stage, bronze_bytes: bytes) -> ParsedTrack:
    fmt = getattr(stage, "source_format", None) or (
        "strava" if stage.source_type == "strava" else "gpx"
    )
    if fmt == "strava" or stage.source_type == "strava":
        payload = json.loads(bronze_bytes.decode("utf-8"))
        activity = payload.get("activity") or {}
        streams = payload.get("streams") or {}
        return parse_strava_streams(
            streams,
            start_date=activity.get("start_date"),
            name=str(activity.get("name") or stage.name),
        )
    return parse_track_with_timeout(
        bronze_bytes,
        format_hint=fmt,
        filename=stage.bronze_object_key,
        stitch_tracks=True,
    )


def run_replay_silver(
    settings: Settings | None = None,
    *,
    project_id: uuid.UUID | None = None,
    stage_id: uuid.UUID | None = None,
    target_etl_version: int | None = None,
    dry_run: bool = False,
    database_url: str | None = None,
) -> ReplayReport:
    cfg = settings or Settings()
    resolved_url = database_url or cfg.database_url
    target_ver = target_etl_version if target_etl_version is not None else current_etl_version()

    engine = create_db_engine(resolved_url, settings=cfg)
    sf = create_session_factory(engine)
    store = build_object_store(cfg)
    replayed = 0
    failed = 0
    try:
        with sf() as db:
            stmt = select(Stage).where(
                (Stage.etl_version < target_ver) & silver_replay_eligible_clause(target_ver)
            )
            if project_id is not None:
                stmt = stmt.where(Stage.project_id == project_id)
            if stage_id is not None:
                stmt = stmt.where(Stage.id == stage_id)
            stages = list(db.scalars(stmt.order_by(Stage.created_at.asc())).all())
            if dry_run:
                return ReplayReport(
                    matched_stages=len(stages),
                    replayed_stages=0,
                    failed_stages=0,
                    target_etl_version=target_ver,
                    dry_run=True,
                )

            for listed in stages:
                stage_id_val = listed.id
                stage = db.scalars(
                    select(Stage)
                    .where(Stage.id == stage_id_val, silver_replay_eligible_clause(target_ver))
                    .with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                ).one_or_none()
                if stage is None:
                    continue
                try:
                    bronze_bytes = store.get_bytes(stage.bronze_object_key)
                    parsed = _parse_bronze_for_replay(stage, bronze_bytes)
                    df, summary = build_silver_dataframe(
                        parsed,
                        trip_id=str(stage.project_id),
                        stage_id=str(stage.id),
                        trim_start_s=stage.trim_start_s,
                        trim_end_s=stage.trim_end_s,
                    )
                    with tempfile.TemporaryDirectory(prefix="trip_replay_") as tmpdir:
                        p_path = write_silver_parquet(df, Path(tmpdir) / f"{stage.id}.parquet")
                        store.put_bytes(
                            stage.silver_object_key,
                            p_path.read_bytes(),
                            content_type="application/vnd.apache.parquet",
                        )
                        chart_gz = build_stage_chart_cache_bytes(
                            p_path,
                            trim_start_s=stage.trim_start_s,
                            trim_end_s=stage.trim_end_s,
                        )
                        store.put_bytes(
                            stage_chart_cache_key(stage.project_id, stage.id),
                            chart_gz,
                            content_type="application/gzip",
                        )
                        ev_path = Path(tmpdir) / f"{stage.id}_events.parquet"
                        names = current_summit_names()
                        build_stage_events_parquet(
                            p_path,
                            ev_path,
                            stage_id=str(stage.id),
                            trim_start_s=stage.trim_start_s,
                            trim_end_s=stage.trim_end_s,
                            summit_names=names,
                        )
                        if ev_path.exists():
                            store_stage_events(
                                store, stage.project_id, stage.id, ev_path.read_bytes(), names
                            )
                    lod_gz = build_lod_cache_payload(
                        parsed.points,
                        trim_start_s=stage.trim_start_s,
                        trim_end_s=stage.trim_end_s,
                    )
                    store.put_bytes(
                        stage_lod_cache_key(stage.project_id, stage.id),
                        lod_gz,
                        content_type="application/gzip",
                    )

                    stage.etl_version = target_ver
                    if not stage.bronze_sha256:
                        stage.bronze_sha256 = hashlib.sha256(bronze_bytes).hexdigest()
                    stage.point_count = summary.point_count
                    stage.distance_m = summary.distance_m
                    stage.elevation_gain_m = summary.elevation_gain_m
                    stage.elevation_loss_m = summary.elevation_loss_m
                    stage.moving_seconds = summary.moving_seconds
                    stage.elapsed_seconds = summary.elapsed_seconds
                    stage.min_lat = summary.min_lat
                    stage.max_lat = summary.max_lat
                    stage.min_lon = summary.min_lon
                    stage.max_lon = summary.max_lon
                    clear_silver_replay_failure(stage)
                    db.commit()
                    replayed += 1
                except Exception as exc:
                    db.rollback()
                    logger.warning("Replay failed for stage %s: %s", stage_id_val, exc)
                    failed += 1
                    record_silver_replay_failure(
                        db, stage_id_val, exc, target_etl_version=target_ver
                    )

            return ReplayReport(
                matched_stages=len(stages),
                replayed_stages=replayed,
                failed_stages=failed,
                target_etl_version=target_ver,
                dry_run=False,
            )
    finally:
        engine.dispose()


def run_process_ingest_jobs(
    settings: Settings | None = None,
    *,
    limit: int = 20,
    dry_run: bool = False,
    database_url: str | None = None,
    max_attempts: int = 5,
    http_client_factory: Callable[[], httpx.Client] | None = None,
) -> IngestProcessReport:
    if limit < 1:
        raise ValueError("limit must be >= 1")
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")

    cfg = settings or Settings()
    resolved_url = database_url or cfg.database_url
    engine = create_db_engine(resolved_url, settings=cfg)
    sf = create_session_factory(engine)
    store = build_object_store(cfg)

    try:
        with sf() as db:
            if dry_run:
                matched = count_pending_ingest_jobs(
                    db,
                    batch_size=limit,
                    max_attempts=max_attempts,
                )
                return IngestProcessReport(
                    matched_jobs=matched,
                    succeeded_jobs=0,
                    ignored_jobs=0,
                    failed_jobs=0,
                    dry_run=True,
                    deferred_jobs=0,
                )

            res = process_pending_ingest_jobs(
                db,
                store,
                cfg,
                batch_size=limit,
                max_attempts=max_attempts,
                http_client_factory=http_client_factory,
            )
            return IngestProcessReport(
                matched_jobs=int(res["claimed"]),
                succeeded_jobs=int(res["succeeded"]),
                ignored_jobs=int(res["ignored"]),
                failed_jobs=int(res["failed"]),
                dry_run=False,
                deferred_jobs=int(res.get("deferred", 0)),
            )
    finally:
        engine.dispose()


def run_ingest_worker_loop(
    settings: Settings | None = None,
    *,
    limit: int = 20,
    dry_run: bool = False,
    database_url: str | None = None,
    poll_interval_s: float = 5.0,
    reap_interval_s: float = 0.0,
    max_attempts: int = 5,
    stop_event: threading.Event | None = None,
    max_iterations: int | None = None,
    http_client_factory: Callable[[], httpx.Client] | None = None,
    weather_provider: WeatherProvider | None = None,
) -> IngestProcessReport:
    if poll_interval_s <= 0.0:
        raise ValueError("poll_interval_s must be > 0")
    if reap_interval_s < 0.0:
        raise ValueError("reap_interval_s must be >= 0")
    if limit < 1:
        raise ValueError("limit must be >= 1")
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")

    cfg = settings or Settings()
    resolved_url = database_url or cfg.database_url
    engine = create_db_engine(resolved_url, settings=cfg)
    sf = create_session_factory(engine)
    store = build_object_store(cfg)
    weather = weather_provider or build_weather_provider(cfg)

    shutdown_event = stop_event or threading.Event()
    prev_sigterm: object = None
    prev_sigint: object = None
    in_main_thread = threading.current_thread() is threading.main_thread()

    def _handle_signal(_signum: int, _frame: object) -> None:
        shutdown_event.set()

    if in_main_thread:
        prev_sigterm = signal.getsignal(signal.SIGTERM)
        prev_sigint = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

    total_matched = 0
    total_succeeded = 0
    total_ignored = 0
    total_failed = 0
    total_deferred = 0

    iterations = 0
    last_reap_mono: float | None = None
    heartbeat_stop = start_service_heartbeat("ingest", stop_event=shutdown_event)

    try:
        while not shutdown_event.is_set():
            try:
                with sf() as db:
                    if dry_run:
                        matched = count_pending_ingest_jobs(
                            db,
                            batch_size=limit,
                            max_attempts=max_attempts,
                        )
                        total_matched += matched
                        claimed = 0
                        deferred = 0
                    else:
                        res = process_pending_ingest_jobs(
                            db,
                            store,
                            cfg,
                            batch_size=limit,
                            max_attempts=max_attempts,
                            http_client_factory=http_client_factory,
                        )
                        claimed = int(res["claimed"])
                        succeeded = int(res["succeeded"])
                        ignored = int(res["ignored"])
                        failed = int(res["failed"])
                        deferred = int(res.get("deferred", 0))
                        total_matched += claimed
                        total_succeeded += succeeded
                        total_ignored += ignored
                        total_failed += failed
                        total_deferred += deferred
                        if claimed > 0 or deferred > 0 or failed > 0:
                            record_ingest_outcome(
                                claimed=claimed,
                                succeeded=succeeded,
                                ignored=ignored,
                                failed=failed,
                                deferred=deferred,
                            )
            except Exception as exc:
                record_ingest_error(type(exc).__name__)
                raise

            if not dry_run:
                try:
                    with sf() as weather_db:
                        process_pending_weather_syncs(
                            weather_db,
                            store,
                            weather,
                            should_stop=shutdown_event.is_set,
                            budget_s=cfg.weather_sync_budget_s,
                            cost_rates=CostRateCard.from_settings(cfg),
                        )
                except Exception as exc:
                    logger.warning("Weather sync processing failed: %s", type(exc).__name__)

            if (
                not dry_run
                and reap_interval_s > 0.0
                and (
                    last_reap_mono is None or (time.monotonic() - last_reap_mono) >= reap_interval_s
                )
            ):
                last_reap_mono = time.monotonic()
                try:
                    with sf() as reap_db:
                        reap_rep = reap_expired(
                            reap_db,
                            store,
                            render_retention_days=cfg.render_retention_days,
                            rate_limit_retention_hours=cfg.rate_limit_retention_hours,
                        )
                        if (
                            reap_rep.sessions_deleted
                            or reap_rep.oauth_states_deleted
                            or reap_rep.rate_limits_deleted
                            or reap_rep.render_jobs_deleted
                            or reap_rep.blobs_deleted
                            or reap_rep.verification_tokens_deleted
                            or reap_rep.password_reset_tokens_deleted
                        ):
                            logger.info(
                                "Periodic retention reap pruned sessions=%d oauth=%d "
                                "rate_limits=%d render_jobs=%d blobs=%d",
                                reap_rep.sessions_deleted,
                                reap_rep.oauth_states_deleted,
                                reap_rep.rate_limits_deleted,
                                reap_rep.render_jobs_deleted,
                                reap_rep.blobs_deleted,
                            )
                except Exception as exc:
                    logger.warning("Periodic retention reap failed: %s", type(exc).__name__)

            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            if dry_run or claimed < limit or deferred > 0:
                shutdown_event.wait(timeout=poll_interval_s)
    finally:
        heartbeat_stop.set()
        if weather_provider is None and isinstance(weather, VisualCrossingProvider):
            weather.close()
        if in_main_thread:
            if prev_sigterm is not None:
                signal.signal(signal.SIGTERM, prev_sigterm)  # type: ignore[arg-type]
            if prev_sigint is not None:
                signal.signal(signal.SIGINT, prev_sigint)  # type: ignore[arg-type]
        engine.dispose()

    return IngestProcessReport(
        matched_jobs=total_matched,
        succeeded_jobs=total_succeeded,
        ignored_jobs=total_ignored,
        failed_jobs=total_failed,
        dry_run=dry_run,
        deferred_jobs=total_deferred,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trip-api", description="Trip Animator API CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    cu = sub.add_parser("create-user", help="Create an active user with Argon2id password hash")
    cu.add_argument("--email", required=True, help="User email address")
    cu.add_argument("--password", default=None, help="User password (>= 12 chars)")
    cu.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read password from standard input",
    )
    cu.add_argument("--display-name", default="", help="Optional display name")
    cu.add_argument("--database-url", default=None, help="Optional database URL override")

    reap_p = sub.add_parser(
        "reap",
        help="Prune expired sessions, OAuth states, stale rate limits, and expired render blobs",
    )
    reap_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Report matching counts without deleting database rows or storage objects",
    )
    reap_p.add_argument(
        "--render-retention-days",
        type=int,
        default=None,
        help="Override RENDER_RETENTION_DAYS",
    )
    reap_p.add_argument(
        "--rate-limit-retention-hours",
        type=int,
        default=None,
        help="Override RATE_LIMIT_RETENTION_HOURS",
    )
    reap_p.add_argument("--database-url", default=None, help="Optional database URL override")
    reap_p.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit summary counts as JSON",
    )

    rep_p = sub.add_parser(
        "replay-silver",
        help="Deterministically replay Bronze telemetry into updated Silver Parquet + caches",
    )
    rep_p.add_argument("--project-id", default=None, help="Optional project UUID filter")
    rep_p.add_argument("--stage-id", default=None, help="Optional stage UUID filter")
    rep_p.add_argument(
        "--target-etl-version",
        type=int,
        default=None,
        help="Override target ETL version",
    )
    rep_p.add_argument("--dry-run", action="store_true", help="Count matching stages only")
    rep_p.add_argument("--database-url", default=None, help="Optional database URL override")
    rep_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    ing_p = sub.add_parser(
        "process-ingest-jobs",
        help="Drain queued Strava webhook ingest_jobs",
    )
    ing_p.add_argument("--limit", type=int, default=20, help="Maximum jobs per run")
    ing_p.add_argument("--dry-run", action="store_true", help="Count matching jobs only")
    ing_p.add_argument("--database-url", default=None, help="Optional database URL override")
    ing_p.add_argument(
        "--loop",
        action="store_true",
        help="Continuously poll and drain queued ingest jobs until SIGTERM/SIGINT",
    )
    ing_p.add_argument(
        "--poll-interval-s",
        type=float,
        default=5.0,
        help="Polling interval in seconds when --loop is enabled",
    )
    ing_p.add_argument(
        "--reap-interval-s",
        type=float,
        default=0.0,
        help="Optional periodic retention reap interval in seconds when --loop is enabled",
    )
    ing_p.add_argument(
        "--max-attempts",
        type=int,
        default=5,
        help="Maximum processing attempts before marking an ingest job failed",
    )
    ing_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    rem_p = sub.add_parser(
        "process-remote-renders",
        help="Dispatch and reconcile remote render jobs for the configured Render Backend",
    )
    rem_p.add_argument("--database-url", default=None, help="Optional database URL override")
    rem_p.add_argument(
        "--loop",
        action="store_true",
        help="Continuously poll until SIGTERM/SIGINT",
    )
    rem_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    cv_p = sub.add_parser("create-voucher", help="Create a redeemable Render Credit voucher")
    cv_p.add_argument("--credits", type=int, required=True, help="Credits granted per redemption")
    cv_p.add_argument(
        "--max-redemptions",
        type=int,
        default=1,
        help="Maximum distinct users who can redeem this voucher",
    )
    cv_p.add_argument("--code", default=None, help="Optional custom voucher code")
    cv_p.add_argument(
        "--expires-in-days",
        type=int,
        default=None,
        help="Optional voucher expiration in days from now",
    )
    cv_p.add_argument("--note", default="", help="Optional operator note")
    cv_p.add_argument("--database-url", default=None, help="Optional database URL override")
    cv_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    lv_p = sub.add_parser("list-vouchers", help="List Render Credit vouchers")
    lv_p.add_argument(
        "--include-inactive",
        action="store_true",
        help="Include revoked, expired, or exhausted vouchers",
    )
    lv_p.add_argument("--database-url", default=None, help="Optional database URL override")
    lv_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    rv_p = sub.add_parser("revoke-voucher", help="Revoke a Render Credit voucher by UUID")
    rv_p.add_argument("--id", required=True, dest="voucher_id", help="Voucher UUID")
    rv_p.add_argument("--database-url", default=None, help="Optional database URL override")
    rv_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    gc_p = sub.add_parser("grant-credits", help="Apply a manual credit adjustment to a user")
    gc_p.add_argument("--email", required=True, help="Target user email address")
    gc_p.add_argument("--delta", type=int, required=True, help="Non-zero credit adjustment delta")
    gc_p.add_argument("--note", default="", help="Optional operator note")
    gc_p.add_argument("--database-url", default=None, help="Optional database URL override")
    gc_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "create-user":
        password: str | None = args.password
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        elif password is None:
            password = getpass.getpass("Password (>= 12 chars): ")
        try:
            user = create_user(
                email=args.email,
                password=password,
                display_name=args.display_name,
                database_url=args.database_url,
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"Created user id={user.id} email={user.email}")
        return 0

    if args.command == "reap":
        try:
            report = run_reap(
                dry_run=bool(args.dry_run),
                render_retention_days=args.render_retention_days,
                rate_limit_retention_hours=args.rate_limit_retention_hours,
                database_url=args.database_url,
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        if args.as_json:
            print(
                json.dumps(
                    {
                        "sessions_deleted": report.sessions_deleted,
                        "oauth_states_deleted": report.oauth_states_deleted,
                        "rate_limits_deleted": report.rate_limits_deleted,
                        "render_jobs_deleted": report.render_jobs_deleted,
                        "blobs_deleted": report.blobs_deleted,
                        "verification_tokens_deleted": report.verification_tokens_deleted,
                        "password_reset_tokens_deleted": report.password_reset_tokens_deleted,
                        "dry_run": report.dry_run,
                    }
                )
            )
        else:
            print(
                f"Reap complete (dry_run={report.dry_run}): "
                f"sessions={report.sessions_deleted} "
                f"oauth_states={report.oauth_states_deleted} "
                f"rate_limits={report.rate_limits_deleted} "
                f"render_jobs={report.render_jobs_deleted} "
                f"blobs={report.blobs_deleted} "
                f"verification_tokens={report.verification_tokens_deleted} "
                f"password_reset_tokens={report.password_reset_tokens_deleted}"
            )
        return 0

    if args.command == "replay-silver":
        try:
            proj_uuid = uuid.UUID(args.project_id) if args.project_id else None
            stage_uuid = uuid.UUID(args.stage_id) if args.stage_id else None
            rep = run_replay_silver(
                project_id=proj_uuid,
                stage_id=stage_uuid,
                target_etl_version=args.target_etl_version,
                dry_run=bool(args.dry_run),
                database_url=args.database_url,
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        if args.as_json:
            print(
                json.dumps(
                    {
                        "matched_stages": rep.matched_stages,
                        "replayed_stages": rep.replayed_stages,
                        "failed_stages": rep.failed_stages,
                        "target_etl_version": rep.target_etl_version,
                        "dry_run": rep.dry_run,
                    }
                )
            )
        else:
            print(
                f"Replay complete (dry_run={rep.dry_run}): matched={rep.matched_stages} "
                f"replayed={rep.replayed_stages} failed={rep.failed_stages}"
            )
        return 0 if rep.failed_stages == 0 else 1

    if args.command == "process-ingest-jobs":
        try:
            if args.loop:
                rep_ing = run_ingest_worker_loop(
                    limit=args.limit,
                    dry_run=bool(args.dry_run),
                    database_url=args.database_url,
                    poll_interval_s=args.poll_interval_s,
                    reap_interval_s=args.reap_interval_s,
                    max_attempts=args.max_attempts,
                )
            else:
                rep_ing = run_process_ingest_jobs(
                    limit=args.limit,
                    dry_run=bool(args.dry_run),
                    database_url=args.database_url,
                    max_attempts=args.max_attempts,
                )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

        if args.as_json:
            print(
                json.dumps(
                    {
                        "matched_jobs": rep_ing.matched_jobs,
                        "succeeded_jobs": rep_ing.succeeded_jobs,
                        "ignored_jobs": rep_ing.ignored_jobs,
                        "failed_jobs": rep_ing.failed_jobs,
                        "deferred_jobs": rep_ing.deferred_jobs,
                        "vault_syncs_claimed": rep_ing.vault_syncs_claimed,
                        "vault_syncs_completed": rep_ing.vault_syncs_completed,
                        "vault_syncs_rate_limited": rep_ing.vault_syncs_rate_limited,
                        "vault_syncs_failed": rep_ing.vault_syncs_failed,
                        "dry_run": rep_ing.dry_run,
                    }
                )
            )
        else:
            print(
                f"Ingest jobs complete (dry_run={rep_ing.dry_run}): "
                f"matched={rep_ing.matched_jobs} succeeded={rep_ing.succeeded_jobs} "
                f"ignored={rep_ing.ignored_jobs} failed={rep_ing.failed_jobs} "
                f"deferred={rep_ing.deferred_jobs} "
                f"vault_syncs={rep_ing.vault_syncs_claimed}"
            )
        return (
            0
            if getattr(args, "loop", False)
            else (0 if rep_ing.failed_jobs == 0 and rep_ing.vault_syncs_failed == 0 else 1)
        )

    if args.command == "process-remote-renders":
        cfg = get_settings()
        resolved_url = args.database_url or cfg.database_url
        engine = create_db_engine(resolved_url, settings=cfg)
        sf = create_session_factory(engine)
        store = build_object_store(cfg)
        backend = build_render_backend(cfg)
        try:
            if args.loop:
                stop_event = threading.Event()

                def _handle_sig(_signum: int, _frame: object) -> None:
                    stop_event.set()

                signal.signal(signal.SIGTERM, _handle_sig)
                signal.signal(signal.SIGINT, _handle_sig)
                run_remote_render_loop(sf, store, cfg, backend, stop_event)
                rep_rem = RemoteRenderCycleReport()
            else:
                rep_rem = process_remote_renders_once(sf, store, cfg, backend)
        finally:
            engine.dispose()

        if args.as_json:
            print(
                json.dumps(
                    {
                        "dispatched": rep_rem.dispatched,
                        "dispatch_failed": rep_rem.dispatch_failed,
                        "reconciled_running": rep_rem.reconciled_running,
                        "reconciled_succeeded": rep_rem.reconciled_succeeded,
                        "reconciled_failed": rep_rem.reconciled_failed,
                        "reconciled_cancelled": rep_rem.reconciled_cancelled,
                    }
                )
            )
        else:
            print(
                f"Remote renders complete: dispatched={rep_rem.dispatched} "
                f"dispatch_failed={rep_rem.dispatch_failed} "
                f"succeeded={rep_rem.reconciled_succeeded} "
                f"failed={rep_rem.reconciled_failed} "
                f"cancelled={rep_rem.reconciled_cancelled}"
            )
        return 0

    if args.command == "create-voucher":
        opt_cfg: Settings | None = get_settings() if args.database_url is None else None
        resolved_url = args.database_url or (opt_cfg.database_url if opt_cfg is not None else "")
        engine = create_db_engine(resolved_url, settings=opt_cfg)
        sf = create_session_factory(engine)
        try:
            with sf() as db:
                info = create_voucher_record(
                    db,
                    credits_amount=args.credits,
                    max_redemptions=args.max_redemptions,
                    code=args.code,
                    expires_in_days=args.expires_in_days,
                    note=args.note,
                )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        finally:
            engine.dispose()

        if args.as_json:
            print(
                json.dumps(
                    {
                        "id": str(info.id),
                        "code": info.code,
                        "code_prefix": info.code_prefix,
                        "credits_amount": info.credits_amount,
                        "max_redemptions": info.max_redemptions,
                        "expires_at": info.expires_at.isoformat() if info.expires_at else None,
                        "note": info.note,
                    }
                )
            )
        else:
            print(
                f"Created voucher id={info.id} code={info.code} "
                f"credits={info.credits_amount} max_redemptions={info.max_redemptions}"
            )
        return 0

    if args.command == "list-vouchers":
        opt_cfg = get_settings() if args.database_url is None else None
        resolved_url = args.database_url or (opt_cfg.database_url if opt_cfg is not None else "")
        engine = create_db_engine(resolved_url, settings=opt_cfg)
        sf = create_session_factory(engine)
        now = datetime.now(UTC)
        try:
            with sf() as db:
                rows = list(
                    db.scalars(
                        select(CreditVoucher).order_by(CreditVoucher.created_at.desc())
                    ).all()
                )
        finally:
            engine.dispose()

        items: list[dict[str, object]] = []
        for v in rows:
            is_expired = v.expires_at is not None and ensure_utc(v.expires_at) <= now
            is_exhausted = v.redemption_count >= v.max_redemptions
            is_active = v.revoked_at is None and not is_expired and not is_exhausted
            if not args.include_inactive and not is_active:
                continue
            items.append(
                {
                    "id": str(v.id),
                    "code_prefix": v.code_prefix,
                    "credits_amount": v.credits_amount,
                    "redemption_count": v.redemption_count,
                    "max_redemptions": v.max_redemptions,
                    "expires_at": ensure_utc(v.expires_at).isoformat() if v.expires_at else None,
                    "revoked_at": ensure_utc(v.revoked_at).isoformat() if v.revoked_at else None,
                    "active": is_active,
                    "note": v.note,
                    "created_at": ensure_utc(v.created_at).isoformat(),
                }
            )
        if args.as_json:
            print(json.dumps(items))
        else:
            for item in items:
                print(
                    f"{item['id']} prefix={item['code_prefix']}... "
                    f"credits={item['credits_amount']} "
                    f"used={item['redemption_count']}/{item['max_redemptions']} "
                    f"active={item['active']} note={item['note']}"
                )
        return 0

    if args.command == "revoke-voucher":
        opt_cfg = get_settings() if args.database_url is None else None
        resolved_url = args.database_url or (opt_cfg.database_url if opt_cfg is not None else "")
        engine = create_db_engine(resolved_url, settings=opt_cfg)
        sf = create_session_factory(engine)
        try:
            vid = uuid.UUID(args.voucher_id)
            with sf() as db:
                v = revoke_voucher_record(db, voucher_id=vid)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        finally:
            engine.dispose()

        if args.as_json:
            print(
                json.dumps(
                    {
                        "id": str(v.id),
                        "code_prefix": v.code_prefix,
                        "revoked_at": (
                            ensure_utc(v.revoked_at).isoformat() if v.revoked_at else None
                        ),
                    }
                )
            )
        else:
            print(f"Revoked voucher id={v.id} prefix={v.code_prefix}...")
        return 0

    if args.command == "grant-credits":
        opt_cfg = get_settings() if args.database_url is None else None
        resolved_url = args.database_url or (opt_cfg.database_url if opt_cfg is not None else "")
        engine = create_db_engine(resolved_url, settings=opt_cfg)
        sf = create_session_factory(engine)
        try:
            with sf() as db:
                user, entry, new_balance = grant_user_credits(
                    db,
                    email=args.email,
                    delta=args.delta,
                    note=args.note,
                )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        finally:
            engine.dispose()

        if args.as_json:
            print(
                json.dumps(
                    {
                        "user_id": str(user.id),
                        "email": user.email,
                        "entry_id": str(entry.id),
                        "delta": entry.delta,
                        "balance": new_balance,
                        "note": entry.note,
                    }
                )
            )
        else:
            print(
                f"Adjusted credits for {user.email}: delta={entry.delta:+d} balance={new_balance}"
            )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
