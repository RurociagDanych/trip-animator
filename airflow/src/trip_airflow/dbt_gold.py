"""Bronze/Silver -> Gold dbt-duckdb materialization task."""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any

import duckdb
from sqlalchemy.orm import Session
from trip_object_store import ObjectStore, S3ObjectStore, gold_user_key
from trip_telemetry import (
    DbtBuildError,
    SummitNamesLoader,
    run_dbt_gold_build,
    summit_names_loader,
)

from trip_airflow.gold.layout import user_gold_db_path, user_gold_dir, user_silver_cache_dir
from trip_airflow.gold.publish import publish_gold_duckdb
from trip_airflow.gold.refs import (
    SilverParquetRef,
    _current_silver_key,
    _list_active_stage_silver_refs,
    discover_silver_parquets,
)
from trip_airflow.gold.silver_cache import (
    GOLD_MAX_MISSING_FRACTION,
    GOLD_MAX_MISSING_STAGES,
    _sync_silver_cache_deltas,
)
from trip_airflow.gold.validate import (
    _dbt_gold_schema_version,
    _gold_schema_version,
    _validate_gold_db,
    validate_gold_marts,
)
from trip_airflow.runtime import resolve_gold_output_dir

logger = logging.getLogger(__name__)

# Re-exported so existing imports from this module keep working.
__all__ = [
    "GOLD_FULL_REFRESH_TIMEOUT_SECONDS",
    "GOLD_MAX_MISSING_FRACTION",
    "GOLD_MAX_MISSING_STAGES",
    "SilverParquetRef",
    "discover_silver_parquets",
    "materialize_gold_marts",
    "publish_gold_duckdb",
    "validate_gold_marts",
]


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


# A full build covers every stage, unlike the incremental delta, and must not time out forever
# while the API serves the Gold-unavailable result for a stale schema version.
GOLD_FULL_REFRESH_TIMEOUT_SECONDS = 1800.0


def materialize_gold_marts(
    db: Session,
    store: ObjectStore,
    user_id: uuid.UUID,
    *,
    gold_dir: Path | str | None = None,
    dbt_project_dir: Path | None = None,
    timeout_seconds: float = 120.0,
    summit_names: SummitNamesLoader | None = None,
) -> dict[str, Any]:
    """Delta-stage one user's active Silver GeoParquets, run an incremental dbt build, swap the DB.

    Only stages of projects the user owns are built, into `users/{user_id}/` under the Gold
    directory; the seed is that user's own local file or object, never another user's.

    The built DB is staged next to the target and validated there; only a candidate that passes
    replaces the previous DB, so a failed validation leaves the served Gold DB untouched.

    The Climb models read the Summit Names file of the current Marked Trails build; the task
    waits for the loader to download it once into its local cache. Without
    `MARKED_TRAILS_BASE_URL`, a published build or a file in it, Climbs get no Summit Names and
    the run still succeeds.
    """
    refs = _list_active_stage_silver_refs(db, user_id)
    # Release the read transaction before S3 downloads and the dbt subprocess run.
    db.rollback()
    if not refs:
        raise ValueError("No Silver Parquet objects referenced by active stages")

    resolved_gold_dir = resolve_gold_output_dir(gold_dir)
    user_dir = user_gold_dir(resolved_gold_dir, user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    target_db = user_gold_db_path(resolved_gold_dir, user_id)
    silver_cache_dir = user_silver_cache_dir(resolved_gold_dir, user_id)

    referenced_count = len(refs)
    downloaded, reused, refs, skipped, missing_unchanged = _sync_silver_cache_deltas(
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
                store.get_file(gold_user_key(user_id), tmp_gold_dir / "trip_analytics.duckdb")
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
        staged_swap = user_dir / f".trip_analytics.duckdb.tmp.{uuid.uuid4().hex}"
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
        "missing_unchanged_stage_ids": missing_unchanged,
    }
