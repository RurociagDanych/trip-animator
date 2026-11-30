"""Load the Summit Names file of a Marked Trails build into a local cache."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from trip_telemetry.summit_names import SummitNames

logger = logging.getLogger(__name__)

SUMMIT_NAMES_FILE = "summit_names.parquet"
SUMMIT_NAMES_CACHE_DIR_ENV = "TRIP_SUMMIT_NAMES_CACHE_DIR"
POINTER_RELOAD_INTERVAL_S = 600.0
KEPT_BUILDS = 2

_POINTER_TIMEOUT_S = 3.0
_FILE_TIMEOUT_S = 60.0
_POINTER_MAX_BYTES = 64 * 1024
# The Europe file is expected in the tens of megabytes; this only stops a runaway download.
_FILE_MAX_BYTES = 1024 * 1024 * 1024
_BUILD_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def summit_names_key(build_id: str) -> str:
    """Object key of a build's Summit Names file in the trail store."""
    return f"builds/{build_id}/{SUMMIT_NAMES_FILE}"


def _is_plain_http_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
    except ValueError:
        return False
    return (
        parsed.scheme in ("http", "https")
        and bool(host)
        and not parsed.query
        and not parsed.fragment
        and "\\" not in value
    )


def resolve_trail_base_url(base_url: str, render_origin: str = "") -> str | None:
    """Absolute trail store base without a trailing slash, or None when there is none to read.

    A root-relative base (the dev proxy) needs the origin of the app to become absolute. An
    unusable value means no Summit Names, never an error.
    """
    base = base_url.strip().rstrip("/")
    if not base:
        return None
    if base.startswith("/"):
        origin = render_origin.strip().rstrip("/")
        if not _is_plain_http_url(origin) or urlsplit(origin).path:
            return None
        base = f"{origin}{base}"
    return base if _is_plain_http_url(base) else None


def default_cache_dir() -> Path:
    """Local cache directory: `TRIP_SUMMIT_NAMES_CACHE_DIR` or a folder in the temp directory."""
    env = os.environ.get(SUMMIT_NAMES_CACHE_DIR_ENV, "").strip()
    return Path(env) if env else Path(tempfile.gettempdir()) / "trip-summit-names"


class _Missing(Exception):
    """The store answered that the object does not exist."""


class SummitNamesLoader:
    """Returns the Summit Names of the current or of a pinned Marked Trails build.

    The file of a build is downloaded once into `cache_dir/<build id>/` and parsed once per
    process. At most the current and the previous build stay on disk and in memory, and
    `current.json` is read at most every `reload_interval_s` per process. Without a base URL,
    a published build or a file in the build the result is `SummitNames.empty()`, not an error.
    A failed read keeps the last good build.
    """

    def __init__(
        self,
        base_url: str | None,
        *,
        cache_dir: Path,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        reload_interval_s: float = POINTER_RELOAD_INTERVAL_S,
    ) -> None:
        self._base = base_url
        self._cache_dir = cache_dir
        self._transport = transport
        self._clock = clock
        self._interval = reload_interval_s
        self._lock = threading.RLock()
        self._current = SummitNames.empty()
        self._checked_at: float | None = None
        self._expected: dict[str, tuple[str | None, int | None]] = {}
        self._loaded: OrderedDict[str, SummitNames] = OrderedDict()
        self._missing_at: dict[str, float] = {}

    def current(self) -> SummitNames:
        """Summit Names of the build `current.json` points to."""
        if not self._base:
            return self._current
        with self._lock:
            now = self._clock()
            if self._checked_at is None or now - self._checked_at >= self._interval:
                self._checked_at = now
                self._refresh_current()
            return self._current

    def pinned(self, build_id: str) -> SummitNames:
        """Summit Names of one build, without reading the pointer."""
        if not self._base or not _BUILD_ID_RE.fullmatch(build_id) or ".." in build_id:
            return SummitNames.empty()
        with self._lock:
            loaded = self._load_build(build_id)
            return loaded if loaded is not None else SummitNames.empty()

    def _refresh_current(self) -> None:
        try:
            pointer = self._get_json("current.json")
        except (_Missing, httpx.HTTPError, ValueError, RecursionError) as exc:
            logger.warning("Summit Names pointer unavailable error_type=%s", type(exc).__name__)
            return
        build_id = pointer.get("current_build_id") if isinstance(pointer, dict) else None
        if (
            not isinstance(pointer, dict)
            or not isinstance(build_id, str)
            or not _BUILD_ID_RE.fullmatch(build_id)
            or ".." in build_id
            or pointer.get("summit_names_key") != summit_names_key(build_id)
        ):
            self._current = SummitNames.empty()
            return
        sha = pointer.get("summit_names_sha256")
        size = pointer.get("summit_names_size_bytes")
        self._expected[build_id] = (
            sha if isinstance(sha, str) else None,
            size if isinstance(size, int) and not isinstance(size, bool) else None,
        )
        loaded = self._load_build(build_id)
        if loaded is not None:
            self._current = loaded
            self._prune(protect=build_id)

    def _load_build(self, build_id: str) -> SummitNames | None:
        """Names of a build, from memory, disk or the store. None means a read failed."""
        hit = self._loaded.get(build_id)
        if hit is not None:
            self._loaded.move_to_end(build_id)
            self._touch(build_id)
            return hit
        missing_at = self._missing_at.get(build_id)
        if missing_at is not None and self._clock() - missing_at < self._interval:
            return SummitNames.empty()
        path = self._cache_dir / build_id / SUMMIT_NAMES_FILE
        names = self._read_cached(path, build_id)
        if names is None:
            try:
                names = self._download(build_id, path)
            except _Missing:
                self._missing_at[build_id] = self._clock()
                return SummitNames.empty()
            except (httpx.HTTPError, OSError, ValueError, RecursionError) as exc:
                logger.warning(
                    "Summit Names file unavailable build=%s error_type=%s",
                    build_id,
                    type(exc).__name__,
                )
                return None
        self._loaded[build_id] = names
        while len(self._loaded) > KEPT_BUILDS:
            self._loaded.popitem(last=False)
        return names

    def _read_cached(self, path: Path, build_id: str) -> SummitNames | None:
        if not path.is_file():
            return None
        try:
            names = SummitNames.from_parquet(path, build_id)
        except Exception:
            logger.warning("Dropping unreadable Summit Names cache build=%s", build_id)
            path.unlink(missing_ok=True)
            return None
        self._touch(build_id)
        return names

    def _touch(self, build_id: str) -> None:
        with contextlib.suppress(OSError):
            os.utime(self._cache_dir / build_id / SUMMIT_NAMES_FILE)

    def _download(self, build_id: str, final_path: Path) -> SummitNames:
        sha, size = self._expected.get(build_id, (None, None))
        final_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = final_path.parent / f".{uuid.uuid4().hex}.tmp"
        try:
            digest = hashlib.sha256()
            total = 0
            limit = size if size is not None else _FILE_MAX_BYTES
            with (
                self._client(_FILE_TIMEOUT_S) as client,
                client.stream("GET", self._url(summit_names_key(build_id))) as response,
            ):
                if response.status_code == 404:
                    raise _Missing
                if response.status_code != 200:
                    raise ValueError(f"status {response.status_code}")
                with tmp_path.open("wb") as handle:
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > limit:
                            raise ValueError("file larger than expected")
                        digest.update(chunk)
                        handle.write(chunk)
            if size is not None and total != size:
                raise ValueError("file size differs from the pointer")
            if sha is not None and digest.hexdigest() != sha.lower():
                raise ValueError("file checksum differs from the pointer")
            names = SummitNames.from_parquet(tmp_path, build_id)
            os.replace(tmp_path, final_path)
            return dataclasses.replace(names, source_path=final_path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def _prune(self, *, protect: str) -> None:
        if not self._cache_dir.is_dir():
            return
        builds: list[tuple[float, Path]] = []
        for entry in self._cache_dir.iterdir():
            file = entry / SUMMIT_NAMES_FILE
            with contextlib.suppress(OSError):
                if file.is_file():
                    builds.append((file.stat().st_mtime, entry))
        builds.sort(key=lambda item: item[0], reverse=True)
        keep = {protect} | {entry.name for _, entry in builds[:KEPT_BUILDS]}
        for _, entry in builds:
            if entry.name not in keep:
                with contextlib.suppress(OSError):
                    (entry / SUMMIT_NAMES_FILE).unlink()
                    entry.rmdir()

    def _url(self, key: str) -> str:
        return f"{self._base}/{key}"

    def _client(self, timeout_s: float) -> httpx.Client:
        return httpx.Client(
            timeout=timeout_s,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        )

    def _get_json(self, key: str) -> Any:
        with (
            self._client(_POINTER_TIMEOUT_S) as client,
            client.stream(
                "GET", self._url(key), headers={"Accept-Encoding": "identity"}
            ) as response,
        ):
            if response.status_code != 200:
                raise _Missing
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > _POINTER_MAX_BYTES:
                    raise ValueError("pointer too large")
        return json.loads(bytes(body))


_registry_lock = threading.Lock()
_registry: dict[tuple[str, str], SummitNamesLoader] = {}


def summit_names_loader(
    base_url: str,
    *,
    render_origin: str = "",
    cache_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> SummitNamesLoader:
    """The per-process loader for a trail store base URL.

    The same loader is returned for the same base and cache directory so that the 10 minute
    pointer interval and the parsed file are shared by every caller in the process. A loader
    with a custom transport is never shared.
    """
    resolved = resolve_trail_base_url(base_url, render_origin)
    directory = cache_dir if cache_dir is not None else default_cache_dir()
    if transport is not None:
        return SummitNamesLoader(resolved, cache_dir=directory, transport=transport)
    key = (resolved or "", str(directory))
    with _registry_lock:
        loader = _registry.get(key)
        if loader is None:
            loader = SummitNamesLoader(resolved, cache_dir=directory)
            _registry[key] = loader
        return loader


def clear_summit_names_loaders() -> None:
    """Forget the shared loaders, so the next call reads the pointer again."""
    with _registry_lock:
        _registry.clear()
