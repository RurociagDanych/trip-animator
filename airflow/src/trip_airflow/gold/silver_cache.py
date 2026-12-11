"""Local Silver Parquet cache staged for dbt, with a delta manifest."""

from __future__ import annotations

import json
import logging
import os
import uuid
from collections.abc import Callable
from pathlib import Path

from trip_object_store import ObjectStore
from trip_telemetry import rewrite_silver_parquet_ids

from trip_airflow.gold.refs import SilverParquetRef

MANIFEST_FILE = ".silver_cache_manifest.json"
_MANIFEST_FORMAT_VERSION = "v2"
# A retire race (trim, split, delete during staging) costs one or two objects; more misses under
# an unchanged key mean store and database disagree, so the build fails rather than publish a Gold
# DB missing those stages. The larger limit applies so small deployments are not held to 10%.
GOLD_MAX_MISSING_STAGES = 5
GOLD_MAX_MISSING_FRACTION = 0.1
logger = logging.getLogger(__name__)


def _list_silver_object_tokens(
    store: ObjectStore,
    active_keys: set[str],
) -> dict[str, str]:
    tokens: dict[str, str] = {}
    # Listing the whole Silver prefix per user build would cost O(users x all objects).
    prefixes = sorted({key.rsplit("/", 1)[0] + "/" for key in active_keys if "/" in key})
    for info in (info for prefix in prefixes for info in store.iter_objects(prefix)):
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
) -> tuple[int, int, list[SilverParquetRef], list[str], list[str]]:
    """Stage `refs` into `cache_dir`.

    Returns (downloaded, reused, refs staged, skipped stage ids, stage ids whose object is
    missing under an unchanged key).

    A missing object means the key was retired after the refs were read (trim, split, delete).
    `current_key` re-reads the stage once: a changed key is downloaded instead, a deleted stage
    or an object still missing under an unchanged key is skipped, so the build does not fail on
    this race. Objects missing under an unchanged key beyond `GOLD_MAX_MISSING_STAGES` or
    `GOLD_MAX_MISSING_FRACTION` of `refs` raise ValueError; stages that were deleted or moved on
    do not count. Any other download error propagates.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = cache_dir / MANIFEST_FILE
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
    missing_unchanged: list[str] = []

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
                missing_unchanged.append(ref.stage_id)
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
    if len(missing_unchanged) > allowed_missing:
        raise ValueError(
            f"{len(missing_unchanged)} of {len(refs)} referenced stages have a missing Silver "
            f"object under an unchanged key, above the limit of {allowed_missing}"
        )
    return downloaded, reused, staged, skipped, missing_unchanged
