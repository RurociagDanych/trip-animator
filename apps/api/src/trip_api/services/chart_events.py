"""Telemetry chart profiles and stage events sidecar caching."""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

from trip_object_store import ObjectStore
from trip_telemetry import (
    StageEventsBundle,
    SummitNames,
    build_chart_cache_from_parquet,
    build_chart_cache_payload,
    build_is_older,
    extract_stage_highlights,
    parse_chart_cache_payload,
    parse_stage_events_parquet_bytes,
    query_telemetry_profile,
    serialize_stage_events_parquet_bytes,
)

# Resolved through the package at call time: it owns the `materialize` binding that tests patch
# and importing it here would be circular.
from trip_api import services
from trip_api.db import (
    Stage,
)
from trip_api.schemas import (
    TelemetryChartOut,
    TelemetryChartPoint,
)
from trip_api.services.keys import stage_chart_cache_key, stage_events_cache_key

logger = logging.getLogger(__name__)


_DEFAULT_CHART_CACHE_POINTS = 1200


def build_stage_chart_cache_bytes(
    parquet_path: Path,
    *,
    max_points: int = _DEFAULT_CHART_CACHE_POINTS,
    trim_start_s: float | None = None,
    trim_end_s: float | None = None,
    silver_object_key: str,
    etl_version: int,
) -> bytes:
    """Build `.chart.json.gz` bytes stamped with Silver provenance for a stage."""
    return build_chart_cache_from_parquet(
        parquet_path,
        max_points=max_points,
        trim_start_s=trim_start_s,
        trim_end_s=trim_end_s,
        silver_object_key=silver_object_key,
        etl_version=etl_version,
    )


def store_stage_events(
    store: ObjectStore, project_id: uuid.UUID, stage_id: uuid.UUID, data: bytes, names: SummitNames
) -> None:
    """Write a stage events sidecar, or drop the old one while no Summit Names build is local.

    Events computed without a build that is still on its way would be served as final, and the
    old sidecar no longer matches the stage, so reads recompute instead.
    """
    events_key = stage_events_cache_key(project_id, stage_id)
    if names.pending:
        store.delete(events_key)
        return
    store.put_bytes(events_key, data, content_type="application/vnd.apache.parquet")


def _downsample_chart_profile(
    profile: list[dict[str, object]],
    target_points: int,
) -> list[dict[str, object]]:
    if len(profile) <= target_points:
        return profile
    if target_points <= 2:
        return [profile[0], profile[-1]] if len(profile) >= 2 else list(profile)
    step = (len(profile) - 1) / (target_points - 1)
    return [profile[round(i * step)] for i in range(target_points)]


def _load_or_build_stage_chart_profile(
    store: ObjectStore,
    project_id: uuid.UUID,
    stage: Stage,
    per_stage_budget: int,
) -> tuple[list[dict[str, object]], float]:
    profile: list[dict[str, object]] | None = None
    chart_key = stage_chart_cache_key(project_id, stage.id)
    if per_stage_budget <= _DEFAULT_CHART_CACHE_POINTS:
        try:
            profile = parse_chart_cache_payload(
                store.get_bytes(chart_key),
                trim_start_s=stage.trim_start_s,
                trim_end_s=stage.trim_end_s,
                silver_object_key=stage.silver_object_key,
                etl_version=stage.etl_version,
            )
        except Exception:
            profile = None
        if profile is not None:
            profile = _downsample_chart_profile(profile, per_stage_budget)

    if profile is None:
        with services.materialize_silver_parquet(store, stage) as parquet_path:
            if per_stage_budget <= _DEFAULT_CHART_CACHE_POINTS:
                full_profile = query_telemetry_profile(
                    parquet_path,
                    max_points=_DEFAULT_CHART_CACHE_POINTS,
                    trim_start_s=stage.trim_start_s,
                    trim_end_s=stage.trim_end_s,
                )
                try:
                    chart_gz = build_chart_cache_payload(
                        full_profile,
                        trim_start_s=stage.trim_start_s,
                        trim_end_s=stage.trim_end_s,
                        max_points=_DEFAULT_CHART_CACHE_POINTS,
                        silver_object_key=stage.silver_object_key,
                        etl_version=stage.etl_version,
                    )
                    store.put_bytes(chart_key, chart_gz, content_type="application/gzip")
                except Exception:
                    logger.warning("Could not persist backfilled chart cache %s", chart_key)
                profile = _downsample_chart_profile(full_profile, per_stage_budget)
            else:
                profile = query_telemetry_profile(
                    parquet_path,
                    max_points=per_stage_budget,
                    trim_start_s=stage.trim_start_s,
                    trim_end_s=stage.trim_end_s,
                )

    has_trim = stage.trim_start_s is not None or stage.trim_end_s is not None
    max_row_dist = max((float(cast(float, row["cum_dist_m"])) for row in profile), default=0.0)
    stage_dist = max_row_dist if has_trim else float(stage.distance_m or 0.0)
    return profile, stage_dist


_stage_events_flights: dict[tuple[uuid.UUID, uuid.UUID], list[Any]] = {}


_stage_events_flights_guard = threading.Lock()


@contextmanager
def _stage_events_flight(project_id: uuid.UUID, stage_id: uuid.UUID) -> Iterator[None]:
    """Serialise recomputes of one stage's events inside this process."""
    key = (project_id, stage_id)
    with _stage_events_flights_guard:
        entry = _stage_events_flights.setdefault(key, [threading.Lock(), 0])
        entry[1] += 1
    try:
        with entry[0]:
            yield
    finally:
        with _stage_events_flights_guard:
            entry[1] -= 1
            if entry[1] == 0:
                _stage_events_flights.pop(key, None)


def _read_stage_events(
    store: ObjectStore, events_key: str, stage: Stage, summit_names: SummitNames | None
) -> StageEventsBundle | None:
    try:
        return parse_stage_events_parquet_bytes(
            store.get_bytes(events_key),
            trim_start_s=stage.trim_start_s,
            trim_end_s=stage.trim_end_s,
            summit_names=summit_names,
            silver_object_key=stage.silver_object_key,
            etl_version=stage.etl_version,
        )
    except Exception:
        return None


def _load_or_build_stage_events(
    store: ObjectStore,
    project_id: uuid.UUID,
    stage: Stage,
    summit_names: SummitNames,
) -> StageEventsBundle:
    """Cached stage events, recomputed when they came from an older Summit Names build.

    A recompute runs once per stage at a time in this process. Nothing is stored while no
    build is local yet, and a sidecar that already carries a newer build is never replaced.
    """
    events_key = stage_events_cache_key(project_id, stage.id)
    bundle = _read_stage_events(store, events_key, stage, summit_names)
    if bundle is not None:
        return bundle

    with _stage_events_flight(project_id, stage.id):
        bundle = _read_stage_events(store, events_key, stage, summit_names)
        if bundle is not None:
            return bundle
        with services.materialize_silver_parquet(store, stage) as parquet_path:
            bundle = extract_stage_highlights(
                parquet_path,
                stage_id=str(stage.id),
                trim_start_s=stage.trim_start_s,
                trim_end_s=stage.trim_end_s,
                summit_names=summit_names,
            )
        if summit_names.pending:
            return bundle
        latest = _read_stage_events(store, events_key, stage, None)
        if (
            latest is not None
            and latest.summit_names_build_id is not None
            and build_is_older(summit_names.build_id, latest.summit_names_build_id)
        ):
            return bundle
        try:
            store.put_bytes(
                events_key,
                serialize_stage_events_parquet_bytes(
                    bundle,
                    silver_object_key=stage.silver_object_key,
                    etl_version=stage.etl_version,
                ),
                content_type="application/vnd.apache.parquet",
            )
        except Exception:
            logger.warning("Could not persist backfilled events sidecar %s", events_key)
    return bundle


def build_project_telemetry_chart(
    store: ObjectStore,
    project_id: uuid.UUID,
    stages: list[Stage],
    max_points: int,
) -> TelemetryChartOut:
    if not stages:
        return TelemetryChartOut(project_id=project_id, total_distance_m=0.0, points=[])

    combined: list[TelemetryChartPoint] = []
    distance_offset = 0.0
    per_stage_budget = max(2, min(max_points, max(25, max_points // len(stages))))

    if len(stages) == 1:
        resolved = [
            _load_or_build_stage_chart_profile(store, project_id, stages[0], per_stage_budget)
        ]
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(stages))) as pool:
            resolved = list(
                pool.map(
                    lambda st: _load_or_build_stage_chart_profile(
                        store, project_id, st, per_stage_budget
                    ),
                    stages,
                )
            )

    for profile, stage_dist in resolved:
        for row in profile:
            d_val = float(cast(float, row["cum_dist_m"]))
            combined.append(
                TelemetryChartPoint(
                    cum_dist_m=round(distance_offset + d_val, 2),
                    elev_m=cast(float | None, row["elev_m"]),
                    speed_mps=float(cast(float, row["speed_mps"])),
                    grade_pct=cast(float | None, row["grade_pct"]),
                    hr_bpm=cast(float | None, row["hr_bpm"]),
                    watts=cast(float | None, row["watts"]),
                )
            )
        distance_offset += stage_dist

    if len(combined) > max_points:
        step = (len(combined) - 1) / (max_points - 1)
        combined = [combined[round(i * step)] for i in range(max_points)]

    return TelemetryChartOut(
        project_id=project_id,
        total_distance_m=round(distance_offset, 2),
        points=combined,
    )
