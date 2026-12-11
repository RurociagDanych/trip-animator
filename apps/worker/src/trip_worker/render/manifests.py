"""Manifest and photo asset loading plus film frame counting for render jobs."""

from __future__ import annotations

import asyncio
import uuid

from trip_object_store import ObjectStore
from trip_telemetry import (
    RenderSpecV2,
)

from trip_worker import runner as _runner
from trip_worker.config import WorkerSettings
from trip_worker.manifest import (
    RenderManifest,
    chunk_manifest_key,
    load_photo_asset,
)
from trip_worker.render.log import logger
from trip_worker.render.models import DbConnection
from trip_worker.renderer import (
    WarmPlaywrightHost,
    probe_manifest_frame_count,
)


def _compute_spec_total_frames(spec_json: dict[str, object]) -> int:
    spec = RenderSpecV2.model_validate(spec_json)
    fps = 15 if spec.is_preview else spec.fps
    duration_s = (
        min(float(spec.duration_seconds), 5.0) if spec.is_preview else float(spec.duration_seconds)
    )
    return max(1, round(duration_s * fps))


def probe_film_frame_count(
    manifest: RenderManifest,
    settings: WorkerSettings,
    browser_host: WarmPlaywrightHost | None = None,
) -> int:
    if browser_host is None:
        return asyncio.run(probe_manifest_frame_count(manifest, settings))

    async def _probe_with_warm_host() -> int:
        browser = await browser_host.acquire_browser()
        try:
            return await probe_manifest_frame_count(manifest, settings, browser=browser)
        except Exception:
            await browser_host.reset_browser()
            raise

    return browser_host.run_coro(_probe_with_warm_host())


def _with_film_frame_count(manifest: RenderManifest, total_frames: int) -> RenderManifest:
    return manifest.model_copy(
        update={"total_frames": total_frames, "duration_s": total_frames / manifest.fps}
    )


def _load_manifest_and_photo_assets(
    conn: DbConnection,
    *,
    job_id: uuid.UUID,
    project_id: uuid.UUID,
    spec_json: dict[str, object],
    settings: WorkerSettings,
    store: ObjectStore,
    load_assets: bool = True,
) -> tuple[bool, RenderManifest | None, dict[str, bytes]]:
    if _runner.is_job_cancelled(conn, job_id=job_id):
        return (True, None, {})
    title = _runner.load_project_title(conn, project_id=project_id)
    stages = _runner.load_project_stages(conn, project_id=project_id)
    photos = _runner.load_project_photos(conn, project_id=project_id)
    photo_assets: dict[str, bytes] = {}
    manifest = _runner.build_render_manifest(
        job_id=job_id,
        project_id=project_id,
        project_title=title,
        spec_json=spec_json,
        stages=stages,
        store=store,
        photos=photos,
        max_points_per_stage=settings.max_manifest_points_per_stage,
        max_total_manifest_points=settings.max_total_manifest_points,
        embed_photo_data_uris=False,
        load_assets=load_assets,
        out_photo_assets=photo_assets if load_assets else None,
        summit_names=_runner.summit_names_loader(
            settings.marked_trails_base_url,
            render_origin=settings.render_base_url,
            service="worker",
        ),
    )
    return (False, manifest, photo_assets)


def _load_pre_serialized_manifest_and_photo_assets(
    conn: DbConnection,
    *,
    job_id: uuid.UUID,
    project_id: uuid.UUID,
    spec_json: dict[str, object],
    settings: WorkerSettings,
    store: ObjectStore,
    load_assets: bool = True,
) -> tuple[bool, RenderManifest | None, dict[str, bytes]]:
    if _runner.is_job_cancelled(conn, job_id=job_id):
        return (True, None, {})

    manifest_key = chunk_manifest_key(job_id)
    manifest: RenderManifest | None = None
    try:
        raw_json = store.get_bytes(manifest_key)
        manifest = RenderManifest.model_validate_json(raw_json)
    except FileNotFoundError:
        manifest = None
    except Exception as exc:
        logger.warning(
            "Failed loading pre-serialized manifest %s: %s; falling back to rebuild",
            manifest_key,
            exc,
        )
        manifest = None

    if manifest is None:
        return _load_manifest_and_photo_assets(
            conn,
            job_id=job_id,
            project_id=project_id,
            spec_json=spec_json,
            settings=settings,
            store=store,
            load_assets=load_assets,
        )

    photo_assets: dict[str, bytes] = {}
    if load_assets and manifest.photos:
        needed_ids = {p.id for p in manifest.photos}
        photos = _runner.load_project_photos(conn, project_id=project_id)
        for photo in photos:
            photo_id_str = str(photo.id)
            if photo_id_str not in needed_ids:
                continue
            photo_assets[photo_id_str] = load_photo_asset(store, manifest.spec, photo)
        loaded_ids = photo_assets.keys()
        missing_ids = needed_ids - loaded_ids
        if missing_ids:
            raise ValueError(
                "Selected photo metadata missing for render: " + ", ".join(sorted(missing_ids))
            )

    return (False, manifest, photo_assets)
