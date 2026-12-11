"""Pure-Python Bronze/Silver -> Gold dbt-duckdb materialization and mart validation tasks."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
from sqlalchemy import select
from sqlalchemy.orm import Session
from trip_api.db import Stage
from trip_object_store import GOLD_DUCKDB_KEY, ObjectStore, S3ObjectStore
from trip_telemetry import (
    DbtBuildError,
    SummitNamesLoader,
    rewrite_silver_parquet_ids,
    run_dbt_gold_build,
    summit_names_loader,
)
from trip_telemetry.duckdb_queries import resolve_dbt_project_dir

from trip_airflow.runtime import resolve_gold_output_dir

_PARITY_TOLERANCE = 1e-6
_SCHEMA_VERSION_VAR = re.compile(r"^\s+gold_schema_version:\s*(\d+)\s*$", re.MULTILINE)
_MANIFEST_FILE = ".silver_cache_manifest.json"
_MANIFEST_FORMAT_VERSION = "v2"
# A retire race (trim, split, delete during staging) costs one or two objects; more misses under
# an unchanged key mean store and database disagree, so the build fails rather than publish a Gold
# DB missing those stages. The larger limit applies so small deployments are not held to 10%.
GOLD_MAX_MISSING_STAGES = 5
GOLD_MAX_MISSING_FRACTION = 0.1
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SilverParquetRef:
    """Validated Silver Parquet object reference."""

    key: str
    project_id: str
    stage_id: str


def _list_active_stage_silver_refs(db: Session) -> list[SilverParquetRef]:
    rows = db.execute(
        select(Stage.project_id, Stage.id, Stage.silver_object_key)
        .where(Stage.silver_object_key != "")
        .order_by(Stage.project_id.asc(), Stage.id.asc())
    ).all()
    refs: list[SilverParquetRef] = []
    for project_id, stage_id, key in rows:
        clean_key = key.strip()
        if not clean_key:
            continue
        refs.append(
            SilverParquetRef(
                key=clean_key,
                project_id=str(project_id),
                stage_id=str(stage_id),
            )
        )
    return refs


def _current_silver_key(db: Session, stage_id: str) -> str | None:
    """Re-read a stage's current Silver key; None when the stage is gone or has no Silver."""
    key = db.execute(
        select(Stage.silver_object_key).where(Stage.id == uuid.UUID(stage_id))
    ).scalar_one_or_none()
    # Do not hold a transaction open across the remaining downloads.
    db.rollback()
    return key.strip() if key and key.strip() else None


def _list_silver_object_tokens(
    store: ObjectStore,
    active_keys: set[str],
) -> dict[str, str]:
    tokens: dict[str, str] = {}
    for info in store.iter_objects("silver/"):
        key = info.key
        if key not in active_keys:
            continue
        lm_str = info.last_modified.isoformat() if info.last_modified is not None else ""
        if info.etag is not None:
            tokens[key] = f"{info.etag}:{info.size}:{lm_str}"
        elif lm_str:
            tokens[key] = f"{info.size}:{lm_str}"
        else:
            tokens[key] = "unknown"
    return dict(sorted(tokens.items()))


def discover_silver_parquets(db: Session) -> dict[str, int]:
    """Discover active stage Silver GeoParquet keys from Postgres and return XCom counts."""
    refs = _list_active_stage_silver_refs(db)
    return {
        "silver_count": len(refs),
        "stage_ids_count": len({ref.stage_id for ref in refs}),
        "project_ids_count": len({ref.project_id for ref in refs}),
    }


def _write_staged_parquet_atomic(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Temp name does not end with .parquet so dbt globs never pick up a partial write.
    tmp_path = dest.with_name(f".{dest.name}.tmp.{uuid.uuid4().hex}")
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, dest)
    finally:
        tmp_path.unlink(missing_ok=True)


def _sync_silver_cache_deltas(
    store: ObjectStore,
    refs: list[SilverParquetRef],
    cache_dir: Path,
    current_key: Callable[[str], str | None],
) -> tuple[int, int, list[SilverParquetRef], list[str]]:
    """Stage `refs` into `cache_dir`; return (downloaded, reused, refs staged, skipped stage ids).

    A missing object means the key was retired after the refs were read (trim, split, delete).
    `current_key` re-reads the stage once: a changed key is downloaded instead, a deleted stage
    or an object still missing under an unchanged key is skipped, so the build does not fail on
    this race. Objects missing under an unchanged key beyond `GOLD_MAX_MISSING_STAGES` or
    `GOLD_MAX_MISSING_FRACTION` of `refs` raise ValueError; stages that were deleted or moved on
    do not count. Any other download error propagates.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = cache_dir / _MANIFEST_FILE
    prev_manifest: dict[str, str] = {}
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prev_manifest = {str(k): str(v) for k, v in loaded.items()}
        except Exception:
            prev_manifest = {}

    active_keys = {ref.key for ref in refs}
    tokens = _list_silver_object_tokens(store, active_keys)
    cache_root = cache_dir.resolve()

    staged_targets: list[tuple[SilverParquetRef, str, Path]] = []
    expected_dests: set[Path] = set()
    for ref in refs:
        rel_path = f"{ref.project_id}/{ref.stage_id}.parquet"
        dest = (cache_dir / rel_path).resolve()
        if not dest.is_relative_to(cache_root):
            raise ValueError(f"Unsafe staged path for Silver key {ref.key!r}")
        staged_targets.append((ref, rel_path, dest))
        expected_dests.add(dest)

    # Sweep any stale or pre-upgrade parquet files so dbt never globs superseded stage files.
    for existing in cache_dir.rglob("*.parquet"):
        if not existing.parent.resolve().is_relative_to(cache_root):
            continue
        if existing.is_symlink() or existing.resolve() not in expected_dests:
            existing.unlink(missing_ok=True)
    # A crash between the temp write and os.replace leaves a temp file no later run would remove.
    for leftover in cache_dir.rglob(".*.tmp.*"):
        if leftover.is_file() or leftover.is_symlink():
            leftover.unlink(missing_ok=True)

    downloaded = 0
    reused = 0
    new_manifest: dict[str, str] = {}
    staged: list[SilverParquetRef] = []
    skipped: list[str] = []
    missing_unchanged = 0

    for ref, rel_path, dest in staged_targets:
        tok = tokens.get(ref.key, "")
        manifest_val = (
            f"{_MANIFEST_FORMAT_VERSION}|{ref.key}|{tok}" if tok and tok != "unknown" else ""
        )
        if manifest_val and prev_manifest.get(rel_path) == manifest_val and dest.is_file():
            reused += 1
            staged.append(ref)
            new_manifest[rel_path] = manifest_val
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = store.get_bytes(ref.key)
        except FileNotFoundError:
            new_key = current_key(ref.stage_id)
            if new_key is None:
                logger.warning(
                    "Skipping stage %s: deleted while staging (Silver %s is gone)",
                    ref.stage_id,
                    ref.key,
                )
                dest.unlink(missing_ok=True)
                skipped.append(ref.stage_id)
                continue
            if new_key == ref.key:
                logger.warning(
                    "Skipping stage %s: Silver %s is missing and the stage key is unchanged",
                    ref.stage_id,
                    ref.key,
                )
                dest.unlink(missing_ok=True)
                skipped.append(ref.stage_id)
                missing_unchanged += 1
                continue
            logger.warning(
                "Stage %s moved to a new Silver key while staging: %s -> %s",
                ref.stage_id,
                ref.key,
                new_key,
            )
            try:
                data = store.get_bytes(new_key)
            except FileNotFoundError:
                logger.warning(
                    "Skipping stage %s: new Silver %s is missing as well", ref.stage_id, new_key
                )
                dest.unlink(missing_ok=True)
                skipped.append(ref.stage_id)
                continue
            ref = SilverParquetRef(key=new_key, project_id=ref.project_id, stage_id=ref.stage_id)
            manifest_val = ""
        _write_staged_parquet_atomic(
            dest,
            rewrite_silver_parquet_ids(data, trip_id=ref.project_id, stage_id=ref.stage_id),
        )
        downloaded += 1
        staged.append(ref)
        new_manifest[rel_path] = manifest_val

    manifest_path.write_text(json.dumps(new_manifest, sort_keys=True), encoding="utf-8")
    allowed_missing = max(GOLD_MAX_MISSING_STAGES, int(GOLD_MAX_MISSING_FRACTION * len(refs)))
    if missing_unchanged > allowed_missing:
        raise ValueError(
            f"{missing_unchanged} of {len(refs)} referenced stages have a missing Silver object "
            f"under an unchanged key, above the limit of {allowed_missing}"
        )
    return downloaded, reused, staged, skipped


def _summit_names_from_env() -> SummitNamesLoader:
    return summit_names_loader(
        os.environ.get("MARKED_TRAILS_BASE_URL", ""),
        render_origin=os.environ.get("RENDER_BASE_URL", ""),
        service="airflow",
    )


def _seeded_db_problem(db_path: Path) -> str | None:
    """Return why the DuckDB file cannot be opened and checkpointed, or None when it can."""
    try:
        con = duckdb.connect(str(db_path))
        try:
            con.execute("CHECKPOINT;")
        finally:
            con.close()
    except duckdb.Error as exc:
        return str(exc)
    return None


def _dbt_gold_schema_version(dbt_project_dir: Path | None) -> int:
    """Return the `gold_schema_version` var of the dbt project the build runs."""
    project_file = resolve_dbt_project_dir(dbt_project_dir) / "dbt_project.yml"
    match = _SCHEMA_VERSION_VAR.search(project_file.read_text(encoding="utf-8"))
    if match is None:
        raise ValueError(f"{project_file} does not define the gold_schema_version var")
    return int(match.group(1))


def _gold_schema_version(db_path: Path) -> int | None:
    """Return the version in `gold_schema_info`, or None when the table or its row is missing."""
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        row = con.execute("SELECT MAX(schema_version) FROM gold_schema_info").fetchone()
    except duckdb.CatalogException:
        return None
    finally:
        con.close()
    return int(row[0]) if row is not None and row[0] is not None else None


# A full build covers every stage, unlike the hourly delta, and must not time out forever
# while the API serves the Gold-unavailable result for a stale schema version.
GOLD_FULL_REFRESH_TIMEOUT_SECONDS = 1800.0


def materialize_gold_marts(
    db: Session,
    store: ObjectStore,
    *,
    gold_dir: Path | str | None = None,
    dbt_project_dir: Path | None = None,
    timeout_seconds: float = 120.0,
    summit_names: SummitNamesLoader | None = None,
    gold_key: str = GOLD_DUCKDB_KEY,
) -> dict[str, Any]:
    """Delta-stage active stage Silver GeoParquets, run incremental dbt Gold build, and swap DB.

    The built DB is staged next to the target and validated there; only a candidate that passes
    replaces the previous DB, so a failed validation leaves the served Gold DB untouched.

    The Climb models read the Summit Names file of the current Marked Trails build; the task
    waits for the loader to download it once into its local cache. Without
    `MARKED_TRAILS_BASE_URL`, a published build or a file in it, Climbs get no Summit Names and
    the run still succeeds.
    """
    refs = _list_active_stage_silver_refs(db)
    # Release the read transaction before S3 downloads and the dbt subprocess run.
    db.rollback()
    if not refs:
        raise ValueError("No Silver Parquet objects referenced by active stages")

    resolved_gold_dir = resolve_gold_output_dir(gold_dir)
    resolved_gold_dir.mkdir(parents=True, exist_ok=True)
    target_db = resolved_gold_dir / "trip_analytics.duckdb"
    silver_cache_dir = resolved_gold_dir / ".silver_cache"

    referenced_count = len(refs)
    downloaded, reused, refs, skipped = _sync_silver_cache_deltas(
        store, refs, silver_cache_dir, lambda stage_id: _current_silver_key(db, stage_id)
    )
    if not refs:
        raise ValueError(
            "No Silver Parquet objects could be staged for active stages "
            f"({referenced_count} referenced, {len(skipped)} skipped)"
        )

    with tempfile.TemporaryDirectory(prefix="trip_dbt_gold_") as tmp_root:
        tmp_path = Path(tmp_root)
        tmp_gold_dir = tmp_path / "gold"
        tmp_gold_dir.mkdir(parents=True, exist_ok=True)

        # Seed existing Gold DuckDB into tmp_gold_dir so dbt incremental models run delta merges
        seeded_existing = False
        if target_db.is_file():
            try:
                shutil.copyfile(target_db, tmp_gold_dir / "trip_analytics.duckdb")
                seeded_existing = True
            except OSError:
                seeded_existing = False
        elif isinstance(store, S3ObjectStore):
            try:
                store.get_file(gold_key, tmp_gold_dir / "trip_analytics.duckdb")
                seeded_existing = True
            except FileNotFoundError:
                seeded_existing = False
            except Exception as exc:
                logger.warning("Best-effort S3 Gold DuckDB seed skipped: %s", exc)
                seeded_existing = False

        silver_glob = str(silver_cache_dir / "*" / "*.parquet")
        source = summit_names if summit_names is not None else _summit_names_from_env()
        names = source.warm()
        summit_names_path = names.source_path
        summit_names_build_id = names.build_id
        if names.pending:
            logger.warning(
                "No Summit Names build could be loaded; the stored Summit Names stay as they are"
            )
        seeded_db = tmp_gold_dir / "trip_analytics.duckdb"
        # A database that cannot be opened is not worth an incremental attempt; with the stored
        # Summit Names pending a full refresh would drop them, so dbt gets to fail on its own.
        full_refresh = False
        if seeded_existing and not names.pending:
            cause = _seeded_db_problem(seeded_db)
            if cause is not None:
                logger.warning(
                    "Seeded Gold DuckDB is not usable, running a full refresh: %s", cause
                )
                seeded_db.unlink(missing_ok=True)
                seeded_db.with_name(seeded_db.name + ".wal").unlink(missing_ok=True)
                seeded_existing = False
                full_refresh = True
        if seeded_existing and not full_refresh:
            expected_version = _dbt_gold_schema_version(dbt_project_dir)
            try:
                seeded_version = _gold_schema_version(seeded_db)
            except duckdb.Error:
                seeded_version = expected_version
            if seeded_version != expected_version:
                logger.warning(
                    "Seeded Gold DuckDB has schema version %s, the dbt project builds %d; "
                    "running a full refresh",
                    "missing" if seeded_version is None else seeded_version,
                    expected_version,
                )
                full_refresh = True
        try:
            run_dbt_gold_build(
                silver_glob,
                tmp_gold_dir,
                dbt_project_dir=dbt_project_dir,
                summit_names_path=summit_names_path,
                summit_names_build_id=summit_names_build_id,
                summit_names_keep_stored=names.pending,
                full_refresh=full_refresh,
                timeout_seconds=(
                    max(timeout_seconds, GOLD_FULL_REFRESH_TIMEOUT_SECONDS)
                    if full_refresh or not seeded_existing
                    else timeout_seconds
                ),
            )
        except DbtBuildError as exc:
            # Only drift between the seeded DB and the models is worth a rebuild; a failed data
            # test would fail again after a full refresh and hide which test it was.
            if not seeded_existing or names.pending or not exc.fixable_by_full_refresh:
                raise
            logger.warning(
                "Seeded Gold DuckDB is not usable for an incremental run, retrying with a full "
                "refresh: %s",
                "; ".join(f"{f.unique_id}: {f.drift_line}" for f in exc.failures),
            )
            (tmp_gold_dir / "trip_analytics.duckdb").unlink(missing_ok=True)
            run_dbt_gold_build(
                silver_glob,
                tmp_gold_dir,
                dbt_project_dir=dbt_project_dir,
                summit_names_path=summit_names_path,
                summit_names_build_id=summit_names_build_id,
                summit_names_keep_stored=names.pending,
                full_refresh=True,
                timeout_seconds=max(timeout_seconds, GOLD_FULL_REFRESH_TIMEOUT_SECONDS),
            )

        built_db = tmp_gold_dir / "trip_analytics.duckdb"
        if not built_db.is_file():
            raise FileNotFoundError("dbt build completed without producing trip_analytics.duckdb")

        # Ensure WAL is checkpointed cleanly before the candidate is copied
        chk_con = duckdb.connect(str(built_db))
        try:
            chk_con.execute("CHECKPOINT;")
        finally:
            chk_con.close()

        # Same directory as the target so os.replace stays an atomic same-filesystem rename.
        staged_swap = resolved_gold_dir / f".trip_analytics.duckdb.tmp.{uuid.uuid4().hex}"
        # finally rather than except Exception: Airflow's timeout and termination exceptions
        # derive from BaseException and must not leave the candidate behind either.
        try:
            shutil.copyfile(built_db, staged_swap)
            _validate_gold_db(
                staged_swap, expected_stage_count=len(refs), dbt_project_dir=dbt_project_dir
            )
            os.replace(staged_swap, target_db)
        finally:
            staged_swap.unlink(missing_ok=True)

    return {
        "status": "success",
        "silver_count": len(refs),
        "stage_ids_count": len({ref.stage_id for ref in refs}),
        "project_ids_count": len({ref.project_id for ref in refs}),
        "downloaded_count": downloaded,
        "cached_count": reused,
        "skipped_stage_ids": skipped,
        "skipped_count": len(skipped),
    }


def publish_gold_duckdb(
    store: ObjectStore,
    *,
    key: str = GOLD_DUCKDB_KEY,
    gold_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Upload the validated Gold DuckDB to `key` when the store is S3; local stores are a no-op."""
    target_db = resolve_gold_output_dir(gold_dir) / "trip_analytics.duckdb"
    if not target_db.is_file():
        raise FileNotFoundError(f"Gold DuckDB not found at {target_db}")
    # Without a shared volume the API reads Gold only from S3, so a build that is not
    # uploaded would leave it serving a stale DB. Upload failures must fail the task.
    if isinstance(store, S3ObjectStore):
        store.put_file(key, target_db)
        return {"published": True, "key": key}
    return {"published": False}


def validate_gold_marts(
    *,
    gold_dir: Path | str | None = None,
    expected_stage_count: int | None = None,
) -> dict[str, Any]:
    """Validate Gold DuckDB marts for existence, completeness, non-negativity, and parity."""
    duckdb_path = resolve_gold_output_dir(gold_dir) / "trip_analytics.duckdb"
    return _validate_gold_db(duckdb_path, expected_stage_count=expected_stage_count)


def _validate_gold_db(
    duckdb_path: Path,
    *,
    expected_stage_count: int | None,
    dbt_project_dir: Path | None = None,
) -> dict[str, Any]:
    """Validate the Gold DuckDB file at `duckdb_path`; shared by candidates and the live DB."""
    if not duckdb_path.is_file():
        raise FileNotFoundError(f"Gold DuckDB database not found at {duckdb_path}")

    con = duckdb.connect(str(duckdb_path), read_only=True)
    try:
        table_rows = con.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'main'
            """
        ).fetchall()
        tables = {str(r[0]) for r in table_rows}
        required_tables = {
            "mart_stage_summary",
            "mart_trip_daily_summary",
            "fct_climbs",
            "fct_splits",
            "fct_dwell_stops",
            "mart_stage_geo_context",
            "mart_user_career_summary",
            "mart_spatial_coverage_h3",
            "gold_schema_info",
        }
        missing_tables = sorted(required_tables - tables)
        if missing_tables:
            raise ValueError(f"Gold DuckDB missing required mart tables: {missing_tables}")

        expected_version = _dbt_gold_schema_version(dbt_project_dir)
        version_row = con.execute("SELECT MAX(schema_version) FROM gold_schema_info").fetchone()
        found_version = (
            int(version_row[0]) if version_row is not None and version_row[0] is not None else None
        )
        if found_version != expected_version:
            raise ValueError(
                f"Gold DuckDB schema version {found_version} does not match the dbt project "
                f"version {expected_version}"
            )

        stage_agg = con.execute(
            """
            SELECT
                COUNT(*)::BIGINT AS stage_rows,
                COALESCE(SUM(point_count), 0)::BIGINT AS total_points,
                COALESCE(SUM(total_distance_m), 0.0)::DOUBLE AS total_distance_m,
                COALESCE(SUM(elevation_gain_m), 0.0)::DOUBLE AS total_elevation_gain_m,
                COALESCE(SUM(elevation_loss_m), 0.0)::DOUBLE AS total_elevation_loss_m,
                COALESCE(SUM(moving_seconds), 0.0)::DOUBLE AS total_moving_seconds,
                COALESCE(SUM(elapsed_seconds), 0.0)::DOUBLE AS total_elapsed_seconds,
                SUM(
                    CASE
                        WHEN point_count IS NULL
                          OR point_count <= 0
                          OR total_distance_m < 0
                          OR elevation_gain_m < 0
                          OR elevation_loss_m < 0
                          OR moving_seconds < 0
                          OR elapsed_seconds < 0
                        THEN 1
                        ELSE 0
                    END
                )::BIGINT AS invalid_rows
            FROM mart_stage_summary
            """
        ).fetchone()
        assert stage_agg is not None

        daily_agg = con.execute(
            """
            SELECT
                COUNT(*)::BIGINT AS daily_rows,
                COALESCE(SUM(stage_count), 0)::BIGINT AS sum_stage_count,
                COALESCE(SUM(total_points), 0)::BIGINT AS sum_total_points,
                COALESCE(SUM(total_distance_m), 0.0)::DOUBLE AS sum_distance_m,
                COALESCE(SUM(total_elevation_gain_m), 0.0)::DOUBLE AS sum_elevation_gain_m,
                COALESCE(SUM(total_elevation_loss_m), 0.0)::DOUBLE AS sum_elevation_loss_m,
                COALESCE(SUM(total_moving_seconds), 0.0)::DOUBLE AS sum_moving_seconds,
                COALESCE(SUM(total_elapsed_seconds), 0.0)::DOUBLE AS sum_elapsed_seconds
            FROM mart_trip_daily_summary
            """
        ).fetchone()
        assert daily_agg is not None
    finally:
        con.close()

    stage_rows = int(stage_agg[0])
    stage_points = int(stage_agg[1])
    stage_dist = float(stage_agg[2])
    stage_gain = float(stage_agg[3])
    stage_loss = float(stage_agg[4])
    stage_moving = float(stage_agg[5])
    stage_elapsed = float(stage_agg[6])
    invalid_rows = int(stage_agg[7] or 0)

    daily_rows = int(daily_agg[0])
    daily_stage_count = int(daily_agg[1])
    daily_points = int(daily_agg[2])
    daily_dist = float(daily_agg[3])
    daily_gain = float(daily_agg[4])
    daily_loss = float(daily_agg[5])
    daily_moving = float(daily_agg[6])
    daily_elapsed = float(daily_agg[7])

    if stage_rows <= 0:
        raise ValueError("mart_stage_summary is empty")
    if expected_stage_count is not None and stage_rows != expected_stage_count:
        raise ValueError(
            f"mart_stage_summary row count ({stage_rows}) != discovered stages "
            f"({expected_stage_count})"
        )
    if invalid_rows > 0:
        raise ValueError(f"mart_stage_summary contains {invalid_rows} invalid/negative row(s)")

    if stage_rows != daily_stage_count:
        raise ValueError(
            f"Stage count parity mismatch: stage={stage_rows} vs daily={daily_stage_count}"
        )
    if stage_points != daily_points:
        raise ValueError(
            f"Point count parity mismatch: stage={stage_points} vs daily={daily_points}"
        )

    float_checks = [
        ("total_distance_m", stage_dist, daily_dist),
        ("elevation_gain_m", stage_gain, daily_gain),
        ("elevation_loss_m", stage_loss, daily_loss),
        ("moving_seconds", stage_moving, daily_moving),
        ("elapsed_seconds", stage_elapsed, daily_elapsed),
    ]
    for metric_name, stage_val, daily_val in float_checks:
        if abs(stage_val - daily_val) > _PARITY_TOLERANCE:
            raise ValueError(f"Mart parity mismatch for {metric_name}: {stage_val} vs {daily_val}")

    return {
        "validated": True,
        "stage_count": stage_rows,
        "daily_row_count": daily_rows,
        "total_points": stage_points,
        "total_distance_m": round(stage_dist, 2),
        "total_elevation_gain_m": round(stage_gain, 2),
    }
