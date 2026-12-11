"""Stage ingest, Silver and cache artifacts, and the public services facade."""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import tempfile
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import (
    contextmanager,
)
from datetime import (
    datetime,
)
from pathlib import Path
from typing import (
    Literal,
    cast,
)

import polars as pl
from sqlalchemy.orm import Session
from trip_object_store import (
    ObjectStore,
    materialize,
)
from trip_telemetry import (
    DEFAULT_ACTIVITY_TYPE,
    ActivityType,
    LodLevel,
    ParsedTrack,
    SummitNames,
    build_lod_cache_from_parquet,
    build_lod_cache_payload,
    build_silver_dataframe,
    build_stage_events_parquet,
    cache_provenance_matches,
    extract_lod_feature_from_cache,
    normalize_activity_type,
    query_stage_kpis,
    query_stage_timeline_points,
    split_silver_dataframe,
    trim_values_match,
    validate_cache_provenance,
    write_silver_parquet,
)

from trip_api.db import (
    Project,
    Stage,
)
from trip_api.deps import ensure_utc
from trip_api.schemas import (
    ClimbHighlightOut,
    DwellStopOut,
    MetricSplitOut,
    PeakEffortOut,
    ProjectHighlightsOut,
    StageFormat,
    StageGeoContextOut,
    TelemetryGeometryOut,
    TelemetryTimelineOut,
    TelemetryTimelinePointOut,
    TelemetryTimelineStageOut,
)
from trip_api.services.chart_events import (
    _load_or_build_stage_events,
    build_project_telemetry_chart,
    build_stage_chart_cache_bytes,
    store_stage_events,
)
from trip_api.services.commit import (
    CommitOutcome,
    PreparedSplitArtifacts,
    PreparedStageArtifacts,
    persist_prepared_stage,
    resolve_failed_commit,
    rollback_split_stage_artifacts,
)
from trip_api.services.keys import (
    current_etl_version,
    delete_objects_by_prefix,
    new_stage_silver_key,
    stage_chart_cache_key,
    stage_events_cache_key,
    stage_lod_cache_key,
)
from trip_api.services.photo_alignment import align_project_photos
from trip_api.services.repository import (
    get_owned_project,
    get_project_photos,
    get_project_stages,
    write_audit_event,
)
from trip_api.services.serializers import (
    audit_event_to_out,
    photo_to_out,
    project_to_out,
    public_photo_to_out,
    public_project_to_out,
    public_stage_to_out,
    render_job_to_out,
    stage_to_out,
    user_to_out,
)
from trip_api.services.streaming import stream_video_response
from trip_api.summit_names import current_summit_names

__all__ = [
    "CommitOutcome",
    "PreparedSplitArtifacts",
    "PreparedStageArtifacts",
    "align_project_photos",
    "audit_event_to_out",
    "build_project_telemetry_chart",
    "build_stage_chart_cache_bytes",
    "current_etl_version",
    "delete_objects_by_prefix",
    "get_owned_project",
    "get_project_photos",
    "get_project_stages",
    "new_stage_silver_key",
    "persist_prepared_stage",
    "photo_to_out",
    "project_to_out",
    "public_photo_to_out",
    "public_project_to_out",
    "public_stage_to_out",
    "render_job_to_out",
    "resolve_failed_commit",
    "rollback_split_stage_artifacts",
    "stage_chart_cache_key",
    "stage_events_cache_key",
    "stage_lod_cache_key",
    "stage_to_out",
    "store_stage_events",
    "stream_video_response",
    "user_to_out",
    "write_audit_event",
]

logger = logging.getLogger(__name__)


def _persist_stage_events_sidecar(
    store: ObjectStore,
    project_id: uuid.UUID,
    stage_id: uuid.UUID,
    parquet_path: Path,
    *,
    trim_start_s: float | None = None,
    trim_end_s: float | None = None,
    summit_names: SummitNames | None = None,
    silver_object_key: str,
    etl_version: int,
) -> None:
    names = summit_names if summit_names is not None else current_summit_names()
    with tempfile.TemporaryDirectory(prefix="trip_events_") as tmpdir:
        out_path = Path(tmpdir) / f"{stage_id}_events.parquet"
        build_stage_events_parquet(
            parquet_path,
            out_path,
            stage_id=str(stage_id),
            trim_start_s=trim_start_s,
            trim_end_s=trim_end_s,
            summit_names=names,
            silver_object_key=silver_object_key,
            etl_version=etl_version,
        )
        if out_path.exists():
            store_stage_events(store, project_id, stage_id, out_path.read_bytes(), names)


def prepare_stage_artifacts(
    *,
    store: ObjectStore,
    project_id: uuid.UUID,
    parsed: ParsedTrack,
    raw_bronze_bytes: bytes,
    bronze_ext: str,
    bronze_content_type: str,
) -> PreparedStageArtifacts:
    stage_id = uuid.uuid4()
    etl_version = current_etl_version()
    full_sha256 = hashlib.sha256(raw_bronze_bytes).hexdigest()
    digest = full_sha256[:16]
    bronze_key = f"bronze/{project_id}/{stage_id}/{digest}.{bronze_ext}"
    silver_key = f"silver/{project_id}/{stage_id}.parquet"
    lod_key = stage_lod_cache_key(project_id, stage_id)
    chart_key = stage_chart_cache_key(project_id, stage_id)
    events_key = stage_events_cache_key(project_id, stage_id)

    store.put_bytes(bronze_key, raw_bronze_bytes, content_type=bronze_content_type)

    df, summary = build_silver_dataframe(
        parsed,
        trip_id=str(project_id),
        stage_id=str(stage_id),
    )
    with tempfile.TemporaryDirectory(prefix="trip_silver_") as tmpdir:
        parquet_path = write_silver_parquet(df, Path(tmpdir) / f"{stage_id}.parquet")
        store.put_bytes(
            silver_key,
            parquet_path.read_bytes(),
            content_type="application/vnd.apache.parquet",
        )
        try:
            chart_gz_bytes = build_stage_chart_cache_bytes(
                parquet_path,
                silver_object_key=silver_key,
                etl_version=etl_version,
            )
            store.put_bytes(chart_key, chart_gz_bytes, content_type="application/gzip")
        except Exception as exc:
            logger.warning("Could not write chart cache for stage %s: %s", stage_id, exc)
        try:
            _persist_stage_events_sidecar(
                store,
                project_id,
                stage_id,
                parquet_path,
                silver_object_key=silver_key,
                etl_version=etl_version,
            )
        except Exception as exc:
            logger.warning("Could not write events sidecar for stage %s: %s", stage_id, exc)

    lod_gz_bytes = build_lod_cache_payload(
        parsed.points,
        silver_object_key=silver_key,
        etl_version=etl_version,
    )
    store.put_bytes(lod_key, lod_gz_bytes, content_type="application/gzip")

    return PreparedStageArtifacts(
        stage_id=stage_id,
        etl_version=etl_version,
        full_sha256=full_sha256,
        bronze_key=bronze_key,
        silver_key=silver_key,
        lod_key=lod_key,
        chart_key=chart_key,
        events_key=events_key,
        summary=summary,
        parsed=parsed,
    )


def _extract_first_ts_utc(df: pl.DataFrame) -> datetime | None:
    if "ts_utc" not in df.columns or df.height == 0:
        return None
    non_null = df.get_column("ts_utc").drop_nulls()
    if non_null.len() == 0:
        return None
    first_val = non_null[0]
    if isinstance(first_val, datetime):
        return ensure_utc(first_val)
    return None


def _build_split_part_blobs(
    tmpdir: Path,
    part_id: uuid.UUID,
    part_df: pl.DataFrame,
    *,
    silver_object_key: str,
    etl_version: int,
) -> tuple[bytes, bytes, bytes, bytes | None]:
    parquet_path = write_silver_parquet(part_df, tmpdir / f"{part_id}.parquet")
    silver_bytes = parquet_path.read_bytes()
    lod_gz = build_lod_cache_from_parquet(
        parquet_path,
        silver_object_key=silver_object_key,
        etl_version=etl_version,
    )
    chart_gz = build_stage_chart_cache_bytes(
        parquet_path,
        silver_object_key=silver_object_key,
        etl_version=etl_version,
    )
    events_path = tmpdir / f"{part_id}_events.parquet"
    names = current_summit_names()
    build_stage_events_parquet(
        parquet_path,
        events_path,
        stage_id=str(part_id),
        summit_names=names,
        silver_object_key=silver_object_key,
        etl_version=etl_version,
    )
    events_bytes = events_path.read_bytes() if events_path.exists() and not names.pending else None
    return silver_bytes, lod_gz, chart_gz, events_bytes


def prepare_split_stage_artifacts(
    *,
    store: ObjectStore,
    stage: Stage,
    split_distance_m: float | None = None,
    split_elapsed_s: float | None = None,
) -> PreparedSplitArtifacts:
    """Build and upload Silver and cache artifacts for splitting a stage into two parts."""
    part1_id = stage.id
    part2_id = uuid.uuid4()
    project_id = stage.project_id
    source_silver_key = stage.silver_object_key
    source_trim_start_s = stage.trim_start_s
    source_trim_end_s = stage.trim_end_s

    with materialize_silver_parquet(store, stage) as parquet_path:
        df = pl.read_parquet(parquet_path)

    part1_df, part1_summary, part2_df, part2_summary = split_silver_dataframe(
        df,
        trip_id=str(project_id),
        part1_stage_id=str(part1_id),
        part2_stage_id=str(part2_id),
        split_distance_m=split_distance_m,
        split_elapsed_s=split_elapsed_s,
    )

    part1_started_at = _extract_first_ts_utc(part1_df)
    part2_started_at = _extract_first_ts_utc(part2_df)

    # Compute keys and version before building caches so prebuilt payloads match DB rows.
    etl_version = current_etl_version()
    part1_silver_key = new_stage_silver_key(project_id, part1_id, previous_key=source_silver_key)
    part2_silver_key = f"silver/{project_id}/{part2_id}.parquet"
    part2_lod_key = stage_lod_cache_key(project_id, part2_id)
    part2_chart_key = stage_chart_cache_key(project_id, part2_id)
    part2_events_key = stage_events_cache_key(project_id, part2_id)

    with tempfile.TemporaryDirectory(prefix="trip_split_") as tmpdir:
        tmp_root = Path(tmpdir)
        p1_silver, p1_lod, p1_chart, p1_events = _build_split_part_blobs(
            tmp_root,
            part1_id,
            part1_df,
            silver_object_key=part1_silver_key,
            etl_version=etl_version,
        )
        p2_silver, p2_lod, p2_chart, p2_events = _build_split_part_blobs(
            tmp_root,
            part2_id,
            part2_df,
            silver_object_key=part2_silver_key,
            etl_version=etl_version,
        )

    prepared = PreparedSplitArtifacts(
        part1_id=part1_id,
        part2_id=part2_id,
        etl_version=etl_version,
        source_silver_key=source_silver_key,
        source_trim_start_s=source_trim_start_s,
        source_trim_end_s=source_trim_end_s,
        part1_silver_key=part1_silver_key,
        part1_lod_gz=p1_lod,
        part1_chart_gz=p1_chart,
        part1_events_bytes=p1_events,
        part2_silver_key=part2_silver_key,
        part2_lod_key=part2_lod_key,
        part2_chart_key=part2_chart_key,
        part2_events_key=part2_events_key,
        part1_summary=part1_summary,
        part2_summary=part2_summary,
        part1_started_at=part1_started_at,
        part2_started_at=part2_started_at,
    )

    try:
        store.put_bytes(
            part2_silver_key,
            p2_silver,
            content_type="application/vnd.apache.parquet",
        )
        store.put_bytes(part2_lod_key, p2_lod, content_type="application/gzip")
        store.put_bytes(part2_chart_key, p2_chart, content_type="application/gzip")
        if p2_events is not None:
            store.put_bytes(
                part2_events_key,
                p2_events,
                content_type="application/vnd.apache.parquet",
            )

        store.put_bytes(
            part1_silver_key,
            p1_silver,
            content_type="application/vnd.apache.parquet",
        )
    except Exception:
        rollback_split_stage_artifacts(store, prepared)
        raise

    return prepared


def ingest_parsed_track(
    *,
    db: Session,
    store: ObjectStore,
    project: Project,
    parsed: ParsedTrack,
    raw_bronze_bytes: bytes,
    bronze_ext: str,
    bronze_content_type: str,
    source_type: Literal["gpx", "strava"],
    stage_name: str,
    day_index: int,
    activity_type: ActivityType = DEFAULT_ACTIVITY_TYPE,
    source_format: StageFormat | None = None,
    external_source_id: str | None = None,
    strava_activity_id: int | None = None,
    auto_align_photos: bool = True,
    max_stages_per_project: int | None = None,
) -> Stage:
    prepared = prepare_stage_artifacts(
        store=store,
        project_id=project.id,
        parsed=parsed,
        raw_bronze_bytes=raw_bronze_bytes,
        bronze_ext=bronze_ext,
        bronze_content_type=bronze_content_type,
    )
    return persist_prepared_stage(
        db=db,
        store=store,
        project=project,
        prepared=prepared,
        source_type=source_type,
        stage_name=stage_name,
        day_index=day_index,
        activity_type=activity_type,
        source_format=source_format,
        external_source_id=external_source_id,
        strava_activity_id=strava_activity_id,
        auto_align_photos=auto_align_photos,
        max_stages_per_project=max_stages_per_project,
    )


def get_silver_total_elapsed_s(store: ObjectStore, stage: Stage) -> float:
    """Return the Silver time span in seconds, or `stage.elapsed_seconds` if it is unreadable.

    A missing object still raises `FileNotFoundError`: callers must tell a retired key from a
    damaged file.
    """
    try:
        with materialize_silver_parquet(store, stage) as parquet_path:
            df = pl.read_parquet(parquet_path, columns=["ts_utc"])
            if df.height == 0 or not bool(df.get_column("ts_utc").is_not_null().all()):
                return stage.elapsed_seconds
            min_ts = df.get_column("ts_utc").min()
            max_ts = df.get_column("ts_utc").max()
            if isinstance(min_ts, datetime) and isinstance(max_ts, datetime):
                return max((max_ts - min_ts).total_seconds(), 0.0)
    except FileNotFoundError:
        raise
    except Exception as exc:
        logger.debug("Falling back to stage.elapsed_seconds for %s: %s", stage.id, exc)
    return stage.elapsed_seconds


@contextmanager
def materialize_silver_parquet(store: ObjectStore, stage: Stage) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="trip_duckdb_one_") as tmpdir:
        yield materialize(store, stage.silver_object_key, Path(tmpdir) / f"{stage.id}.parquet")


@contextmanager
def materialize_silver_parquets(
    store: ObjectStore,
    stages: list[Stage],
) -> Iterator[list[tuple[Stage, Path]]]:
    with tempfile.TemporaryDirectory(prefix="trip_duckdb_") as tmpdir:
        tmp_root = Path(tmpdir)

        def _fetch_one(stage: Stage) -> tuple[Stage, Path]:
            target = tmp_root / f"{stage.id}.parquet"
            return stage, materialize(store, stage.silver_object_key, target)

        if len(stages) <= 1:
            yield [_fetch_one(s) for s in stages]
            return

        with ThreadPoolExecutor(max_workers=min(8, len(stages))) as pool:
            temp_pairs = list(pool.map(_fetch_one, stages))
        yield temp_pairs


def validate_and_build_stage_lod_cache(
    store: ObjectStore,
    stage: Stage,
    *,
    trim_start_s: float | None,
    trim_end_s: float | None,
) -> bytes:
    with materialize_silver_parquet(store, stage) as parquet_path:
        if trim_start_s is not None or trim_end_s is not None:
            kpis = query_stage_kpis(
                parquet_path,
                trim_start_s=trim_start_s,
                trim_end_s=trim_end_s,
            )
            if int(kpis["point_count"]) <= 0:
                raise ValueError("Trim window excludes all telemetry points")
        return build_lod_cache_from_parquet(
            parquet_path,
            trim_start_s=trim_start_s,
            trim_end_s=trim_end_s,
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version,
        )


def persist_or_delete_stage_lod_cache(
    store: ObjectStore,
    stage: Stage,
    gz_bytes: bytes,
) -> None:
    lod_key = stage_lod_cache_key(stage.project_id, stage.id)
    try:
        store.put_bytes(lod_key, gz_bytes, content_type="application/gzip")
    except Exception:
        logger.warning("Failed to write LOD cache for stage %s; deleting stale cache", stage.id)
        try:
            store.delete(lod_key)
        except Exception:
            logger.warning("Failed to delete stale LOD cache key %s", lod_key)


def persist_or_delete_stage_chart_cache(
    store: ObjectStore,
    stage: Stage,
    gz_bytes: bytes,
) -> None:
    chart_key = stage_chart_cache_key(stage.project_id, stage.id)
    try:
        store.delete(stage_timeline_cache_key(stage.project_id, stage.id))
    except Exception:
        logger.warning("Failed to delete stale timeline cache for stage %s", stage.id)
    try:
        store.put_bytes(chart_key, gz_bytes, content_type="application/gzip")
    except Exception:
        logger.warning("Failed to write chart cache for stage %s; deleting stale cache", stage.id)
        try:
            store.delete(chart_key)
        except Exception:
            logger.warning("Failed to delete stale chart cache key %s", chart_key)


def invalidate_or_rebuild_stage_lod_cache(store: ObjectStore, stage: Stage) -> None:
    lod_key = stage_lod_cache_key(stage.project_id, stage.id)
    try:
        gz_bytes = validate_and_build_stage_lod_cache(
            store,
            stage,
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
        )
        store.put_bytes(lod_key, gz_bytes, content_type="application/gzip")
    except ValueError:
        raise
    except Exception:
        logger.warning("Failed to rebuild LOD cache for stage %s; deleting stale cache", stage.id)
        try:
            store.delete(lod_key)
        except Exception:
            logger.warning("Failed to delete stale LOD cache key %s", lod_key)


def build_stage_geometry_feature(
    store: ObjectStore,
    stage: Stage,
    lod: LodLevel,
) -> dict[str, object]:
    lod_key = stage_lod_cache_key(stage.project_id, stage.id)
    has_trim = stage.trim_start_s is not None or stage.trim_end_s is not None

    feature: dict[str, object] | None = None
    try:
        cached_gz = store.get_bytes(lod_key)
        feature = extract_lod_feature_from_cache(
            cached_gz,
            lod,
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version,
        )
    except FileNotFoundError:
        feature = None
    except Exception:
        feature = None

    trimmed_kpis: dict[str, object] | None = None
    if feature is None or has_trim:
        with materialize_silver_parquet(store, stage) as parquet_path:
            if feature is None:
                gz_bytes = build_lod_cache_from_parquet(
                    parquet_path,
                    trim_start_s=stage.trim_start_s,
                    trim_end_s=stage.trim_end_s,
                    silver_object_key=stage.silver_object_key,
                    etl_version=stage.etl_version,
                )
                try:
                    store.put_bytes(lod_key, gz_bytes, content_type="application/gzip")
                except Exception:
                    logger.warning("Could not persist backfilled LOD cache %s", lod_key)
                feature = extract_lod_feature_from_cache(
                    gz_bytes,
                    lod,
                    trim_start_s=stage.trim_start_s,
                    trim_end_s=stage.trim_end_s,
                    silver_object_key=stage.silver_object_key,
                    etl_version=stage.etl_version,
                )
            if has_trim:
                trimmed_kpis = query_stage_kpis(
                    parquet_path,
                    trim_start_s=stage.trim_start_s,
                    trim_end_s=stage.trim_end_s,
                )

    if feature is None:
        raise ValueError(f"Failed to extract {lod} geometry for stage {stage.id}")

    raw_props = feature.get("properties")
    props: dict[str, object] = dict(raw_props) if isinstance(raw_props, dict) else {}
    activity_type = normalize_activity_type(stage.activity_type, DEFAULT_ACTIVITY_TYPE)
    props.update(
        {
            "stage_id": str(stage.id),
            "name": stage.name,
            "day_index": stage.day_index,
            "stage_order": stage.stage_order,
            "source_type": stage.source_type,
            "activity_type": activity_type,
            "distance_m": (
                float(cast(float, trimmed_kpis["total_distance_m"]))
                if trimmed_kpis is not None
                else stage.distance_m
            ),
            "elevation_gain_m": (
                float(cast(float, trimmed_kpis["elevation_gain_m"]))
                if trimmed_kpis is not None
                else stage.elevation_gain_m
            ),
        }
    )
    feature["id"] = str(stage.id)
    feature["properties"] = props
    return feature


def build_project_geometry_collection(
    store: ObjectStore,
    project_id: uuid.UUID,
    stages: list[Stage],
    lod: LodLevel,
) -> TelemetryGeometryOut:
    if not stages:
        return TelemetryGeometryOut(project_id=project_id, features=[])

    if len(stages) == 1:
        features = [build_stage_geometry_feature(store, stages[0], lod)]
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(stages))) as pool:
            features = list(
                pool.map(lambda st: build_stage_geometry_feature(store, st, lod), stages)
            )
    return TelemetryGeometryOut(project_id=project_id, features=features)


TIMELINE_CACHE_SCHEMA_VERSION = 1


def stage_timeline_cache_key(project_id: uuid.UUID, stage_id: uuid.UUID) -> str:
    return f"silver/{project_id}/{stage_id}.timeline.v{TIMELINE_CACHE_SCHEMA_VERSION}.json.gz"


def build_timeline_cache_payload(
    points: list[TelemetryTimelinePointOut],
    *,
    trim_start_s: float | None,
    trim_end_s: float | None,
    silver_object_key: str,
    etl_version: int,
) -> bytes:
    """Serialize stage timeline points into a gzip-compressed cache payload with provenance."""
    validate_cache_provenance(silver_object_key, etl_version)
    envelope = {
        "v": TIMELINE_CACHE_SCHEMA_VERSION,
        "silver_object_key": silver_object_key,
        "etl_version": etl_version,
        "trim_start_s": trim_start_s,
        "trim_end_s": trim_end_s,
        "points": [[pt.cum_dist_m, pt.ts_ms] for pt in points],
    }
    raw_json = json.dumps(envelope, separators=(",", ":")).encode("utf-8")
    return gzip.compress(raw_json, compresslevel=6, mtime=0)


def parse_timeline_cache_payload(
    raw_gz_bytes: bytes,
    *,
    trim_start_s: float | None,
    trim_end_s: float | None,
    silver_object_key: str,
    etl_version: int,
) -> list[TelemetryTimelinePointOut] | None:
    """Decompress and validate a stage timeline cache payload against provenance and trim."""
    try:
        data = json.loads(gzip.decompress(raw_gz_bytes).decode("utf-8"))
        if not isinstance(data, dict) or data.get("v") != TIMELINE_CACHE_SCHEMA_VERSION:
            return None
        if not cache_provenance_matches(
            data.get("silver_object_key"),
            data.get("etl_version"),
            silver_object_key=silver_object_key,
            etl_version=etl_version,
        ):
            return None
        if not trim_values_match(data.get("trim_start_s"), trim_start_s):
            return None
        if not trim_values_match(data.get("trim_end_s"), trim_end_s):
            return None
        pts = data["points"]
        if not isinstance(pts, list):
            return None
        return [TelemetryTimelinePointOut(cum_dist_m=p[0], ts_ms=p[1]) for p in pts]
    except Exception:
        return None


def _build_stage_timeline(
    store: ObjectStore,
    project_id: uuid.UUID,
    stage: Stage,
) -> TelemetryTimelineStageOut:
    cache_key = stage_timeline_cache_key(project_id, stage.id)
    points: list[TelemetryTimelinePointOut] | None = None
    try:
        points = parse_timeline_cache_payload(
            store.get_bytes(cache_key),
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version,
        )
    except Exception:
        points = None

    if points is None:
        with materialize_silver_parquet(store, stage) as parquet_path:
            raw_points = query_stage_timeline_points(
                parquet_path,
                trim_start_s=stage.trim_start_s,
                trim_end_s=stage.trim_end_s,
            )
        points = [
            TelemetryTimelinePointOut(cum_dist_m=pt.cum_dist_m, ts_ms=pt.ts_ms) for pt in raw_points
        ]
        try:
            store.put_bytes(
                cache_key,
                build_timeline_cache_payload(
                    points,
                    trim_start_s=stage.trim_start_s,
                    trim_end_s=stage.trim_end_s,
                    silver_object_key=stage.silver_object_key,
                    etl_version=stage.etl_version,
                ),
                content_type="application/gzip",
            )
        except Exception:
            logger.warning("Could not persist timeline cache %s", cache_key)
    return TelemetryTimelineStageOut(
        stage_id=stage.id, stage_order=stage.stage_order, points=points
    )


def build_project_timeline(
    store: ObjectStore,
    project_id: uuid.UUID,
    stages: list[Stage],
) -> TelemetryTimelineOut:
    if not stages:
        return TelemetryTimelineOut(project_id=project_id, stages=[])
    if len(stages) == 1:
        resolved = [_build_stage_timeline(store, project_id, stages[0])]
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(stages))) as pool:
            resolved = list(
                pool.map(lambda st: _build_stage_timeline(store, project_id, st), stages)
            )
    return TelemetryTimelineOut(project_id=project_id, stages=resolved)


def build_project_highlights(
    store: ObjectStore,
    project_id: uuid.UUID,
    stages: list[Stage],
    summit_names: SummitNames | None = None,
) -> ProjectHighlightsOut:
    if not stages:
        return ProjectHighlightsOut(project_id=project_id)
    names = summit_names if summit_names is not None else current_summit_names()

    total_project_distance = sum(max(float(s.distance_m or 0.0), 0.0) for s in stages)
    all_climbs: list[ClimbHighlightOut] = []
    all_splits: list[MetricSplitOut] = []
    all_dwells: list[DwellStopOut] = []
    all_peaks: list[PeakEffortOut] = []
    all_geo: list[StageGeoContextOut] = []

    if len(stages) == 1:
        bundles = [_load_or_build_stage_events(store, project_id, stages[0], names)]
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(stages))) as pool:
            bundles = list(
                pool.map(
                    lambda st: _load_or_build_stage_events(store, project_id, st, names), stages
                )
            )

    distance_offset = 0.0
    for stage, bundle in zip(stages, bundles, strict=True):
        denom = total_project_distance if total_project_distance > 0 else max(stage.distance_m, 1.0)
        for idx, c in enumerate(bundle.climbs):
            sd = float(c.start_dist_m)
            ed = float(c.end_dist_m)
            all_climbs.append(
                ClimbHighlightOut(
                    id=str(c.id or f"{stage.id}-climb-{idx}"),
                    stage_id=stage.id,
                    name=str(c.name or f"Climb {idx + 1}"),
                    summit_name=c.summit_name,
                    category=c.category,
                    start_dist_m=round(distance_offset + sd, 2),
                    end_dist_m=round(distance_offset + ed, 2),
                    start_progress=round(min(max((distance_offset + sd) / denom, 0.0), 1.0), 6),
                    end_progress=round(min(max((distance_offset + ed) / denom, 0.0), 1.0), 6),
                    summit_progress=round(
                        min(
                            max(
                                (distance_offset + sd + (ed - sd) * float(c.summit_progress))
                                / denom,
                                0.0,
                            ),
                            1.0,
                        ),
                        6,
                    ),
                    summit_lat=float(c.summit_lat),
                    summit_lon=float(c.summit_lon),
                    summit_elev_m=float(c.summit_elev_m),
                    distance_m=float(c.distance_m),
                    elevation_gain_m=float(c.elevation_gain_m),
                    avg_grade_pct=float(c.avg_grade_pct),
                    max_grade_pct=float(c.max_grade_pct),
                    fiets_score=float(c.fiets_score),
                )
            )
        for sp in bundle.splits:
            all_splits.append(
                MetricSplitOut(
                    stage_id=stage.id,
                    split_index=int(sp.split_index),
                    split_km=int(sp.split_index) + 1,
                    distance_m=float(sp.distance_m),
                    elapsed_seconds=float(sp.duration_s),
                    moving_seconds=float(sp.duration_s),
                    elevation_gain_m=sp.elev_gain_m,
                    elevation_loss_m=sp.elev_loss_m,
                    avg_speed_mps=float(sp.avg_speed_mps),
                    avg_grade_pct=sp.avg_grade_pct,
                    avg_hr_bpm=sp.avg_hr_bpm,
                    avg_watts=sp.avg_watts,
                )
            )
        for idx, dw in enumerate(bundle.dwell_stops):
            cd = float(dw.start_dist_m)
            all_dwells.append(
                DwellStopOut(
                    id=str(dw.id or f"{stage.id}-dwell-{idx}"),
                    stage_id=stage.id,
                    lat=float(dw.lat),
                    lon=float(dw.lon),
                    cum_dist_m=round(distance_offset + cd, 2),
                    progress=round(min(max((distance_offset + cd) / denom, 0.0), 1.0), 6),
                    duration_seconds=float(dw.duration_s),
                    started_at=dw.started_at_utc,
                    ended_at=dw.ended_at_utc,
                    inferred_kind=str(dw.suggested_icon),
                )
            )
        for pk in bundle.peak_efforts:
            win_s = int(pk.window_s)
            win_label = f"{win_s // 60}m" if win_s >= 60 and win_s % 60 == 0 else f"{win_s}s"
            all_peaks.append(
                PeakEffortOut(
                    stage_id=stage.id,
                    metric=str(pk.metric),
                    window_label=win_label,
                    window_seconds=win_s,
                    value=float(pk.value),
                    start_dist_m=round(distance_offset + float(pk.start_dist_m), 2),
                    end_dist_m=round(distance_offset + float(pk.end_dist_m), 2),
                )
            )
        countries_list = list(bundle.geo_context.countries)
        all_geo.append(
            StageGeoContextOut(
                stage_id=stage.id,
                countries=countries_list,
                regions=list(bundle.geo_context.regions),
                passes=list(bundle.geo_context.passes),
                primary_country=countries_list[0] if countries_list else None,
            )
        )

        distance_offset += max(float(stage.distance_m or 0.0), 0.0)

    return ProjectHighlightsOut(
        project_id=project_id,
        climbs=all_climbs,
        splits=all_splits,
        dwell_stops=all_dwells,
        peak_efforts=all_peaks,
        geo_context=all_geo,
    )
