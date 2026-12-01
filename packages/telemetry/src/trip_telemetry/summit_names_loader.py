"""Load the Summit Names file of a Marked Trails build into a local cache."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import logging
import os
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from trip_telemetry.summit_names import (
    SummitNames,
    SummitNamesMissing,
    SummitNamesPin,
    SummitNamesUnavailable,
    build_order,
)

logger = logging.getLogger(__name__)

SUMMIT_NAMES_FILE = "summit_names.parquet"
SUMMIT_NAMES_CACHE_DIR_ENV = "TRIP_SUMMIT_NAMES_CACHE_DIR"
POINTER_KEY = "current.json"
VERIFIED_FILE = "verified.json"
POINTER_SCHEMA_VERSION = 1
POINTER_RELOAD_INTERVAL_S = 600.0
BACKOFF_START_S = 60.0
BACKOFF_CAP_S = 600.0
KEPT_BUILDS = 3

_POINTER_DEADLINE_S = 3.0
_POINTER_PHASE_TIMEOUT_S = 1.0
_FILE_DEADLINE_S = 120.0
_FILE_PHASE_TIMEOUT_S = 10.0
_POINTER_MAX_BYTES = 64 * 1024
# CloudFront answers 403, not 404, for a key that does not exist in the bucket.
_GONE_STATUSES = (403, 404)
_PINNED_ATTEMPTS = 3
_PINNED_PAUSES_S = (1.0, 2.0)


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


def default_cache_dir(service: str = "default") -> Path:
    """Local cache directory: `TRIP_SUMMIT_NAMES_CACHE_DIR`, else a per-user, per-service folder."""
    env = os.environ.get(SUMMIT_NAMES_CACHE_DIR_ENV, "").strip()
    if env:
        return Path(env)
    root = os.environ.get("XDG_CACHE_HOME", "").strip() or str(Path.home() / ".cache")
    return Path(root) / "trip-animator" / "summit-names" / service


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _spawn_thread(task: Callable[[], None]) -> None:
    threading.Thread(target=task, name="summit-names-refresh", daemon=True).start()


class _Missing(Exception):
    """The store answered that the object does not exist."""


@dataclasses.dataclass(slots=True)
class _Failure:
    attempts: int
    retry_at: float
    missing: bool


class SummitNamesLoader:
    """Returns the Summit Names of the current or of a pinned Marked Trails build.

    The file of a build is downloaded once into `cache_dir/<build id>/` and parsed once per
    process, next to a `verified.json` that records the size and SHA-256 it was checked
    against. At most `KEPT_BUILDS` builds stay on disk and in memory; the least recently used
    one goes first and a build in use never does. The size and SHA-256 that `current.json`
    (or a render pin) carries are checked on every download and on every cached file that is
    loaded. A build adopted from disk without the pointer is checked against its own
    `verified.json` instead, which relies on build ids never being reused.

    No network call happens while the state lock is held, and `current()` never waits for one:
    `current.json` is read (at most every `reload_interval_s`) and new files are downloaded by
    one background refresh, single-flight per build id. The first call, and every refresh
    that cannot read the pointer while nothing is loaded, use the newest build in the cache
    whose file still matches its `verified.json`, from disk only and never by downloading. The
    cache directory is private to the service user, which is what makes that record
    trustworthy. Without such a build, `current()` returns empty names marked `pending` until
    the first one is verified. A failed download of the current build is retried with
    exponential backoff. Without a base URL, or when the
    pointer names no usable build, the result is `SummitNames.empty()` and not pending. A
    failed pointer read keeps the last known pointer; a 404 pointer keeps the last good build.
    """

    def __init__(
        self,
        base_url: str | None,
        *,
        cache_dir: Path,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        reload_interval_s: float = POINTER_RELOAD_INTERVAL_S,
        spawn: Callable[[Callable[[], None]], None] = _spawn_thread,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._base = base_url
        self._cache_dir = cache_dir
        self._transport = transport
        self._clock = clock
        self._interval = reload_interval_s
        self._spawn = spawn
        self._sleep = sleep if sleep is not None else _pause
        self._lock = threading.Lock()
        self._current = SummitNames.empty()
        self._current_pin: SummitNamesPin | None = None
        self._pointer: SummitNamesPin | None = None
        self._local_checked = False
        self._checked_at: float | None = None
        self._settled = False
        self._refresh_done: threading.Event | None = None
        self._loaded: OrderedDict[str, SummitNames] = OrderedDict()
        self._inflight: dict[str, threading.Event] = {}
        self._failures: dict[str, _Failure] = {}

    def current(self) -> SummitNames:
        """Summit Names of the build `current.json` points to, without waiting for the network.

        Returns the newest verified build in memory. While the first one is still loading the
        result is empty and `pending`; a background refresh runs when the pointer is due.
        """
        if not self._base:
            return self._current
        self._ensure_local()
        self._refresh_in_background()
        return self._snapshot()

    def current_pin(self) -> SummitNamesPin | None:
        """Pin of the build `current()` serves, or None when there is none yet."""
        if not self._base:
            return None
        self._ensure_local()
        self._refresh_in_background()
        with self._lock:
            return self._current_pin

    def warm(self) -> SummitNames:
        """Read the pointer and load the current build in the calling thread, then return it.

        For start-up, command line tools and batch tasks that can wait. A refresh already in
        flight is joined instead of repeated.
        """
        if not self._base:
            return self._current
        self._ensure_local()
        event, mine = self._claim_refresh(force=True)
        if mine:
            self._run_refresh()
        elif event is not None:
            event.wait(_FILE_DEADLINE_S + _POINTER_DEADLINE_S)
        return self._snapshot()

    def pinned(self, build_id: str, *, sha256: str, size_bytes: int) -> SummitNames:
        """Summit Names of one build, checked against the given SHA-256 and size.

        Does not read the pointer. Waits for the file when it is not local yet, so it is for
        render workers and background loops, not for request threads. Raises
        `SummitNamesMissing` when the store has no such file (404 or 403) and
        `SummitNamesUnavailable` for any other failure (server error, timeout, checksum
        mismatch) after `_PINNED_ATTEMPTS` attempts with short pauses, so the caller can fail
        the job instead of using empty names. These attempts ignore the backoff window that
        `current()` keeps. A pin that is not valid gives no features.
        """
        if not self._base:
            return SummitNames.empty()
        pin = _make_pin(build_id, sha256, size_bytes)
        if pin is None:
            return SummitNames.empty()
        deadline = self._clock() + _FILE_DEADLINE_S
        for attempt in range(_PINNED_ATTEMPTS):
            loaded = self._load_build(
                build_id, pin.sha256, pin.size_bytes, retry_now=True, deadline=deadline
            )
            if loaded is not None:
                self._prune(protect=build_id)
                return loaded
            with self._lock:
                failure = self._failures.get(build_id)
            if failure is not None and failure.missing:
                raise SummitNamesMissing(build_id)
            last = attempt == _PINNED_ATTEMPTS - 1
            if last or self._clock() + _PINNED_PAUSES_S[attempt] >= deadline:
                break
            self._sleep(_PINNED_PAUSES_S[attempt])
        raise SummitNamesUnavailable(build_id)

    def _ensure_local(self) -> None:
        with self._lock:
            if self._local_checked:
                return
            self._local_checked = True
        self._adopt_local()

    def _adopt_local(self) -> None:
        """Serve the newest verified build in the cache when no build is loaded yet."""
        with self._lock:
            if self._current.build_id is not None or not self._cache_dir.is_dir():
                return
        # verified.json is trusted only in a private cache directory.
        try:
            self._ensure_cache_dir()
        except OSError:
            logger.warning("Summit Names cache directory is not private; not adopting local builds")
            return
        candidates: list[tuple[tuple[int, int, int, int], SummitNamesPin]] = []
        with contextlib.suppress(OSError):
            for entry in self._cache_dir.iterdir():
                pin = self._read_verified(entry)
                order = build_order(entry.name)
                if pin is not None and order is not None:
                    candidates.append((order, pin))
        for _, pin in sorted(candidates, key=lambda item: item[0], reverse=True):
            names = self._load_local(pin)
            if names is None:
                continue
            with self._lock:
                if self._current.build_id is None:
                    self._current = names
                    self._current_pin = pin
                    self._settled = True
            return

    def _load_local(self, pin: SummitNamesPin) -> SummitNames | None:
        """Names of a build from memory or disk only; never touches the network."""
        with self._lock:
            hit = self._loaded.get(pin.build_id)
            if hit is not None:
                self._loaded.move_to_end(pin.build_id)
                return hit
        path = self._cache_dir / pin.build_id / SUMMIT_NAMES_FILE
        names = self._read_cached(path, pin.build_id, pin.sha256, pin.size_bytes)
        if names is None:
            return None
        with self._lock:
            self._loaded[pin.build_id] = names
            while len(self._loaded) > KEPT_BUILDS:
                self._loaded.popitem(last=False)
        self._touch(pin.build_id)
        return names

    @staticmethod
    def _read_verified(entry: Path) -> SummitNamesPin | None:
        try:
            raw = json.loads((entry / VERIFIED_FILE).read_text())
            sha, size = raw["sha256"], raw["size_bytes"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not isinstance(sha, str) or not isinstance(size, int) or isinstance(size, bool):
            return None
        return _make_pin(entry.name, sha, size)

    def _snapshot(self) -> SummitNames:
        with self._lock:
            if self._current.build_id is None and not self._settled:
                return SummitNames.empty(pending=True)
            return self._current

    def _due(self, now: float) -> bool:
        if self._checked_at is None or now - self._checked_at >= self._interval:
            return True
        pointer = self._pointer
        if pointer is None or pointer.build_id in self._loaded:
            return False
        failure = self._failures.get(pointer.build_id)
        return failure is None or now >= failure.retry_at

    def _claim_refresh(self, *, force: bool) -> tuple[threading.Event | None, bool]:
        """Returns (event of the refresh in flight, True when the caller now owns the refresh)."""
        with self._lock:
            if self._refresh_done is not None:
                return self._refresh_done, False
            now = self._clock()
            if not force and not self._due(now):
                return None, False
            self._checked_at = now
            self._refresh_done = threading.Event()
            return self._refresh_done, True

    def _refresh_in_background(self) -> None:
        _, mine = self._claim_refresh(force=False)
        if mine:
            self._spawn(self._run_refresh)

    def _run_refresh(self) -> None:
        try:
            self._refresh()
        except Exception:
            logger.exception("Summit Names refresh failed")
        finally:
            with self._lock:
                done, self._refresh_done = self._refresh_done, None
            if done is not None:
                done.set()

    def _refresh(self) -> None:
        try:
            raw = self._get_json(POINTER_KEY)
        except _Missing:
            logger.warning("Summit Names pointer not found, keeping the last good build")
            self._adopt_local()
            with self._lock:
                if self._current.build_id is None:
                    self._settled = True
            return
        except (httpx.HTTPError, OSError, ValueError, RecursionError) as exc:
            logger.warning("Summit Names pointer unavailable error_type=%s", type(exc).__name__)
            self._adopt_local()
            raw = None
        else:
            pointer = self._parse_pointer(raw)
            with self._lock:
                self._pointer = pointer
                if pointer is None:
                    self._current = SummitNames.empty()
                    self._current_pin = None
                    self._settled = True
        with self._lock:
            pointer = self._pointer
        if pointer is None:
            return
        names = self._load_build(pointer.build_id, pointer.sha256, pointer.size_bytes)
        if names is None:
            self._adopt_local()
            return
        with self._lock:
            self._current = names
            self._current_pin = pointer
            self._settled = True
        self._prune(protect=pointer.build_id)

    @staticmethod
    def _parse_pointer(raw: Any) -> SummitNamesPin | None:
        """The build a `current.json` payload names, or None when it names no usable build."""
        if not isinstance(raw, dict):
            logger.warning("Summit Names pointer is not an object")
            return None
        if raw.get("schema_version") != POINTER_SCHEMA_VERSION:
            logger.warning(
                "Summit Names pointer has an unsupported schema_version=%r",
                raw.get("schema_version"),
            )
            return None
        build_id = raw.get("current_build_id")
        sha = raw.get("summit_names_sha256")
        size = raw.get("summit_names_size_bytes")
        if not isinstance(build_id, str) or raw.get("summit_names_key") != summit_names_key(
            build_id
        ):
            return None
        if not isinstance(sha, str) or not isinstance(size, int) or isinstance(size, bool):
            logger.warning("Summit Names pointer lacks a valid size or checksum build=%s", build_id)
            return None
        pin = _make_pin(build_id, sha, size)
        if pin is None:
            logger.warning("Summit Names pointer has an unusable build id, size or checksum")
        return pin

    def _load_build(
        self,
        build_id: str,
        sha256: str,
        size: int,
        *,
        retry_now: bool = False,
        deadline: float | None = None,
    ) -> SummitNames | None:
        """Names of a build, from memory, disk or the store. None means it is not available.

        One caller per build id does the work; the others wait for it and share the result.
        `retry_now` skips the backoff window of a failed (not missing) download. `deadline`
        (clock time) bounds both the wait for another caller and this caller's download.
        """
        while True:
            with self._lock:
                hit = self._loaded.get(build_id)
                if hit is not None:
                    self._loaded.move_to_end(build_id)
                    break
                failure = self._failures.get(build_id)
                if (
                    failure is not None
                    and self._clock() < failure.retry_at
                    and not (retry_now and not failure.missing)
                ):
                    return None
                event = self._inflight.get(build_id)
                leader = event is None
                if event is None:
                    event = threading.Event()
                    self._inflight[build_id] = event
            if not leader:
                if deadline is None:
                    event.wait(_FILE_DEADLINE_S + _POINTER_DEADLINE_S)
                    continue
                remaining = deadline - self._clock()
                if remaining <= 0 or not event.wait(remaining):
                    return None
                continue
            try:
                names = self._obtain(build_id, sha256, size, deadline)
            except _Missing:
                self._record_failure(build_id, missing=True)
                names = None
            except (httpx.HTTPError, OSError, ValueError, RecursionError) as exc:
                logger.warning(
                    "Summit Names file unavailable build=%s error_type=%s",
                    build_id,
                    type(exc).__name__,
                )
                self._record_failure(build_id, missing=False)
                names = None
            finally:
                with self._lock:
                    self._inflight.pop(build_id, None)
                event.set()
            if names is None:
                return None
            with self._lock:
                self._loaded[build_id] = names
                self._failures.pop(build_id, None)
                while len(self._loaded) > KEPT_BUILDS:
                    self._loaded.popitem(last=False)
            hit = names
            break
        self._touch(build_id)
        return hit

    def _record_failure(self, build_id: str, *, missing: bool) -> None:
        with self._lock:
            previous = self._failures.get(build_id)
            attempts = previous.attempts + 1 if previous is not None else 1
            delay = min(BACKOFF_START_S * 2 ** (attempts - 1), BACKOFF_CAP_S)
            self._failures[build_id] = _Failure(attempts, self._clock() + delay, missing)

    def _obtain(self, build_id: str, sha256: str, size: int, deadline: float | None) -> SummitNames:
        self._ensure_cache_dir()
        path = self._cache_dir / build_id / SUMMIT_NAMES_FILE
        cached = self._read_cached(path, build_id, sha256, size)
        names = (
            cached if cached is not None else self._download(build_id, path, sha256, size, deadline)
        )
        self._write_verified(path.parent, sha256, size)
        return names

    @staticmethod
    def _write_verified(directory: Path, sha256: str, size: int) -> None:
        tmp = directory / f".{uuid.uuid4().hex}.json.tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as handle:
                json.dump({"sha256": sha256, "size_bytes": size}, handle)
            os.replace(tmp, directory / VERIFIED_FILE)
        except OSError:
            logger.warning("Could not record the verified Summit Names build in %s", directory.name)
        finally:
            tmp.unlink(missing_ok=True)

    def _ensure_cache_dir(self) -> None:
        self._cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self._cache_dir.stat()
        if info.st_uid != os.getuid():
            raise OSError("Summit Names cache directory belongs to another user")
        if info.st_mode & 0o077:
            self._cache_dir.chmod(0o700)

    def _read_cached(self, path: Path, build_id: str, sha256: str, size: int) -> SummitNames | None:
        if not path.is_file():
            return None
        try:
            if path.stat().st_size != size or _sha256_file(path) != sha256:
                logger.warning(
                    "Dropping Summit Names cache that fails its checks build=%s", build_id
                )
                _drop_cached(path)
                return None
            return SummitNames.from_parquet(path, build_id)
        except Exception:
            logger.warning("Dropping unreadable Summit Names cache build=%s", build_id)
            _drop_cached(path)
            return None

    def _touch(self, build_id: str) -> None:
        with contextlib.suppress(OSError):
            os.utime(self._cache_dir / build_id / SUMMIT_NAMES_FILE)

    def _download(
        self, build_id: str, final_path: Path, sha256: str, size: int, deadline: float | None
    ) -> SummitNames:
        final_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp_path = final_path.parent / f".{uuid.uuid4().hex}.tmp"
        try:
            digest = hashlib.sha256()
            total = 0
            own_deadline = self._clock() + _FILE_DEADLINE_S
            deadline = own_deadline if deadline is None else min(deadline, own_deadline)
            with (
                self._client(_FILE_PHASE_TIMEOUT_S) as client,
                client.stream("GET", self._url(summit_names_key(build_id))) as response,
            ):
                if response.status_code in _GONE_STATUSES:
                    logger.warning(
                        "Summit Names file is gone build=%s status=%s",
                        build_id,
                        response.status_code,
                    )
                    raise _Missing
                if response.status_code != 200:
                    raise ValueError(f"status {response.status_code}")
                fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > size:
                            raise ValueError("file larger than the pointer says")
                        if self._clock() > deadline:
                            raise TimeoutError("file download passed its deadline")
                        digest.update(chunk)
                        handle.write(chunk)
            if total != size:
                raise ValueError("file size differs from the pointer")
            if digest.hexdigest() != sha256:
                raise ValueError("file checksum differs from the pointer")
            names = SummitNames.from_parquet(tmp_path, build_id)
            os.replace(tmp_path, final_path)
            return dataclasses.replace(names, source_path=final_path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def _prune(self, *, protect: str) -> None:
        """Delete the least recently used builds beyond `KEPT_BUILDS`, never one in use."""
        if not self._cache_dir.is_dir():
            return
        with self._lock:
            in_use = {protect, *self._loaded, *self._inflight}
        builds: list[tuple[float, Path]] = []
        with contextlib.suppress(OSError):
            for entry in self._cache_dir.iterdir():
                file = entry / SUMMIT_NAMES_FILE
                with contextlib.suppress(OSError):
                    if file.is_file():
                        builds.append((file.stat().st_mtime, entry))
                    elif entry.is_dir() and entry.name not in in_use:
                        (entry / VERIFIED_FILE).unlink(missing_ok=True)
                        entry.rmdir()
        builds.sort(key=lambda item: item[0], reverse=True)
        keep = in_use | {entry.name for _, entry in builds[:KEPT_BUILDS]}
        for _, entry in builds:
            if entry.name not in keep:
                with contextlib.suppress(OSError):
                    (entry / SUMMIT_NAMES_FILE).unlink()
                    (entry / VERIFIED_FILE).unlink(missing_ok=True)
                    entry.rmdir()

    def _url(self, key: str) -> str:
        return f"{self._base}/{key}"

    def _client(self, phase_timeout_s: float) -> httpx.Client:
        return httpx.Client(
            timeout=phase_timeout_s,
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        )

    def _get_json(self, key: str) -> Any:
        """GET a small JSON object within one total deadline, checked between chunks."""
        deadline = self._clock() + _POINTER_DEADLINE_S
        with (
            self._client(_POINTER_PHASE_TIMEOUT_S) as client,
            client.stream(
                "GET", self._url(key), headers={"Accept-Encoding": "identity"}
            ) as response,
        ):
            if response.status_code == 404:
                raise _Missing
            if response.status_code != 200:
                raise ValueError(f"status {response.status_code}")
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > _POINTER_MAX_BYTES:
                    raise ValueError("pointer too large")
                if self._clock() > deadline:
                    raise TimeoutError("pointer read passed its deadline")
        return json.loads(bytes(body))


def _make_pin(build_id: str, sha256: str, size_bytes: int) -> SummitNamesPin | None:
    """The one validation of a build id, SHA-256 and size, shared with the render pin."""
    try:
        return SummitNamesPin(build_id=build_id, sha256=sha256, size_bytes=size_bytes)
    except ValueError:
        return None


def _drop_cached(path: Path) -> None:
    path.unlink(missing_ok=True)
    (path.parent / VERIFIED_FILE).unlink(missing_ok=True)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


_registry_lock = threading.Lock()
_registry: dict[tuple[str, str], SummitNamesLoader] = {}


def summit_names_loader(
    base_url: str,
    *,
    render_origin: str = "",
    cache_dir: Path | None = None,
    service: str = "default",
    transport: httpx.BaseTransport | None = None,
) -> SummitNamesLoader:
    """The per-process loader for a trail store base URL.

    The same loader is returned for the same base and cache directory so that the 10 minute
    pointer interval and the parsed file are shared by every caller in the process. A loader
    with a custom transport is never shared. `service` only names the default cache folder.
    """
    resolved = resolve_trail_base_url(base_url, render_origin)
    directory = cache_dir if cache_dir is not None else default_cache_dir(service)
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
