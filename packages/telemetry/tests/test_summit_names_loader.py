from __future__ import annotations

import hashlib
import importlib
import json
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from summit_support import Feature, write_summit_names
from trip_telemetry import (
    SummitNames,
    SummitNamesLoader,
    SummitNamesMissing,
    SummitNamesUnavailable,
    summit_names_loader,
)

BASE = "https://trails.example.test/marked-trails"
FEATURES = [Feature(1, "Colle Esempio", "pass", 100.0, 0.0, 2100.0)]


class FakeStore:
    """In-memory trail store behind an httpx mock transport that counts requests."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.files: dict[str, bytes] = {}
        self.pointer: dict[str, object] | None = None
        self.requests: list[str] = []
        self.fail_status: int | None = None
        self.on_file: Callable[[], None] | None = None

    def add_build(self, build_id: str, features: list[Feature], *, publish: bool = True) -> None:
        path = write_summit_names(
            self.tmp_path / "store" / build_id / "summit_names.parquet", features
        )
        data = path.read_bytes()
        self.files[f"builds/{build_id}/summit_names.parquet"] = data
        if publish:
            self.pointer = {
                "schema_version": 1,
                "current_build_id": build_id,
                "pmtiles_key": f"builds/{build_id}/marked-trails.pmtiles",
                "summit_name_count": len(features),
                "summit_names_key": f"builds/{build_id}/summit_names.parquet",
                "summit_names_size_bytes": len(data),
                "summit_names_sha256": hashlib.sha256(data).hexdigest(),
            }

    def count(self, suffix: str) -> int:
        return sum(1 for url in self.requests if url.endswith(suffix))

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            self.requests.append(url)
            assert url.startswith(BASE + "/")
            key = url.removeprefix(BASE + "/")
            if key == "current.json":
                if self.pointer is None:
                    return httpx.Response(404)
                return httpx.Response(200, content=json.dumps(self.pointer).encode())
            if self.on_file is not None and key.endswith("summit_names.parquet"):
                self.on_file()
            if self.fail_status is not None and key.endswith("summit_names.parquet"):
                return httpx.Response(self.fail_status)
            if key in self.files:
                return httpx.Response(200, content=self.files[key])
            return httpx.Response(404)

        return httpx.MockTransport(handler)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def store(tmp_path: Path) -> FakeStore:
    return FakeStore(tmp_path)


@pytest.fixture(autouse=True)
def _no_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    module = importlib.import_module("trip_telemetry.summit_names_loader")
    monkeypatch.setattr(module, "_pause", lambda seconds: None)


@pytest.fixture
def clock() -> Clock:
    return Clock()


def _inline(task: Callable[[], None]) -> None:
    task()


def _loader(store: FakeStore, tmp_path: Path, clock: Clock, base: str = BASE) -> SummitNamesLoader:
    return SummitNamesLoader(
        base,
        cache_dir=tmp_path / "cache",
        transport=store.transport(),
        clock=clock,
        spawn=_inline,
    )


def _checks(store: FakeStore, build_id: str) -> dict[str, object]:
    data = store.files[f"builds/{build_id}/summit_names.parquet"]
    return {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}


def test_current_reads_pointer_and_loads_features(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    names = _loader(store, tmp_path, clock).current()
    assert names.build_id == "2026-11-30"
    assert len(names) == 1


def test_no_base_url_gives_no_features_and_no_request(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    loader = SummitNamesLoader(
        "", cache_dir=tmp_path / "cache", transport=store.transport(), clock=clock, spawn=_inline
    )
    names = loader.current()
    assert names.build_id is None
    assert len(names) == 0
    assert store.requests == []


def test_no_published_build_gives_no_features(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    names = _loader(store, tmp_path, clock).current()
    assert names.build_id is None
    assert len(names) == 0


def test_pointer_without_summit_fields_gives_no_features(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.pointer = {
        "current_build_id": "2026-11-29",
        "pmtiles_key": "builds/2026-11-29/marked-trails.pmtiles",
    }
    names = _loader(store, tmp_path, clock).current()
    assert names.build_id is None
    assert len(names) == 0
    assert store.count("summit_names.parquet") == 0


def test_pointer_with_null_summit_fields_gives_no_features(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.pointer = {
        "current_build_id": "2026-11-29",
        "pmtiles_key": "builds/2026-11-29/marked-trails.pmtiles",
        "summit_name_count": None,
        "summit_names_key": None,
        "summit_names_size_bytes": None,
        "summit_names_sha256": None,
    }
    assert len(_loader(store, tmp_path, clock).current()) == 0


def test_missing_file_gives_no_features_without_error(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    del store.files["builds/2026-11-30/summit_names.parquet"]
    names = _loader(store, tmp_path, clock).current()
    assert names.build_id is None
    assert len(names) == 0


def test_checksum_mismatch_gives_no_features_and_keeps_nothing_on_disk(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    assert store.pointer is not None
    store.pointer["summit_names_sha256"] = "0" * 64
    assert len(_loader(store, tmp_path, clock).current()) == 0
    assert not list((tmp_path / "cache").rglob("summit_names.parquet"))


def test_pointer_is_read_at_most_every_ten_minutes(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    loader = _loader(store, tmp_path, clock)
    loader.current()
    clock.now += 599.0
    loader.current()
    assert store.count("current.json") == 1
    clock.now += 2.0
    loader.current()
    assert store.count("current.json") == 2
    assert store.count("summit_names.parquet") == 1


def test_a_new_build_is_downloaded_once_after_the_interval(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    loader = _loader(store, tmp_path, clock)
    assert loader.current().build_id == "2026-11-30"
    store.add_build("2026-12-07", [*FEATURES, Feature(2, "Passo Nuovo", "pass", 900.0, 0.0, None)])
    assert loader.current().build_id == "2026-11-30"
    clock.now += 601.0
    names = loader.current()
    assert names.build_id == "2026-12-07"
    assert len(names) == 2
    clock.now += 601.0
    loader.current()
    assert store.count("2026-12-07/summit_names.parquet") == 1


def test_a_failing_pointer_read_keeps_the_last_good_build(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    loader = _loader(store, tmp_path, clock)
    loader.current()
    store.pointer = None
    clock.now += 601.0
    assert loader.current().build_id == "2026-11-30"


def _build_dirs(tmp_path: Path) -> list[str]:
    return sorted(p.parent.name for p in (tmp_path / "cache").rglob("summit_names.parquet"))


def test_only_three_files_stay_on_disk(store: FakeStore, tmp_path: Path, clock: Clock) -> None:
    loader = _loader(store, tmp_path, clock)
    for build_id in ("2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23"):
        store.add_build(build_id, FEATURES)
        loader.current()
        clock.now += 601.0
    assert _build_dirs(tmp_path) == ["2026-11-09", "2026-11-16", "2026-11-23"]


def test_the_least_recently_used_file_is_evicted_not_the_oldest_build(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    loader = _loader(store, tmp_path, clock)
    for build_id in ("2026-11-02", "2026-11-09", "2026-11-16"):
        store.add_build(build_id, FEATURES)
        loader.current()
        clock.now += 601.0
    loader.pinned("2026-11-02", **_checks(store, "2026-11-02"))
    store.add_build("2026-11-23", FEATURES)
    loader.current()
    assert _build_dirs(tmp_path) == ["2026-11-02", "2026-11-16", "2026-11-23"]


def test_a_render_worker_that_only_pins_builds_keeps_three_files(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    loader = _loader(store, tmp_path, clock)
    build_ids = ("2026-11-02", "2026-11-09", "2026-11-16", "2026-11-23", "2026-11-30")
    for build_id in build_ids:
        store.add_build(build_id, FEATURES, publish=False)
        assert len(loader.pinned(build_id, **_checks(store, build_id))) == 1
    assert _build_dirs(tmp_path) == list(build_ids[-3:])


def test_file_is_cached_on_disk_across_loaders_keyed_by_build_id(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    _loader(store, tmp_path, clock).current()
    _loader(store, tmp_path, clock).current()
    assert store.count("summit_names.parquet") == 1


def test_pinned_build_does_not_read_the_pointer(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    names = _loader(store, tmp_path, clock).pinned("2026-11-23", **_checks(store, "2026-11-23"))
    assert names.build_id == "2026-11-23"
    assert len(names) == 1
    assert store.count("current.json") == 0


def test_pinned_build_without_a_file_raises_missing(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    with pytest.raises(SummitNamesMissing):
        _loader(store, tmp_path, clock).pinned("2026-11-23", sha256="a" * 64, size_bytes=10)


@pytest.mark.parametrize("build_id", ["../x", "a/b", "", "2026-11-23/../../x", ".."])
def test_pinned_build_id_with_path_characters_is_refused(
    store: FakeStore, tmp_path: Path, clock: Clock, build_id: str
) -> None:
    names = _loader(store, tmp_path, clock).pinned(build_id, sha256="a" * 64, size_bytes=10)
    assert len(names) == 0
    assert store.requests == []


def test_root_relative_base_resolves_against_the_render_origin(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(404)

    loader = summit_names_loader(
        "/tiles/marked-trails",
        render_origin="http://caddy",
        cache_dir=tmp_path / "cache-rel",
        transport=httpx.MockTransport(handler),
    )
    loader.current()
    assert seen == ["http://caddy/tiles/marked-trails/current.json"]


def test_root_relative_base_without_origin_means_no_features(tmp_path: Path) -> None:
    loader = summit_names_loader("/tiles/marked-trails", cache_dir=tmp_path / "cache-none")
    assert len(loader.current()) == 0


def _warm_loader(store: FakeStore, tmp_path: Path, clock: Clock) -> SummitNamesLoader:
    """Loader with real background threads."""
    return SummitNamesLoader(
        BASE, cache_dir=tmp_path / "cache", transport=store.transport(), clock=clock
    )


def _wait_for(condition: Callable[[], bool], timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, "condition not met in time"
        time.sleep(0.01)


def test_first_current_returns_pending_empty_names_without_waiting(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    tasks: list[Callable[[], None]] = []
    loader = SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=store.transport(),
        clock=clock,
        spawn=tasks.append,
    )
    first = loader.current()
    assert first.build_id is None
    assert first.pending
    assert store.requests == []
    tasks.pop()()
    second = loader.current()
    assert second.build_id == "2026-11-30"
    assert not second.pending


def test_no_published_build_settles_to_empty_names_that_are_not_pending(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    loader = _loader(store, tmp_path, clock)
    assert not loader.current().pending


def test_unreachable_store_keeps_names_pending(tmp_path: Path, clock: Clock) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    loader = SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=httpx.MockTransport(refuse),
        clock=clock,
        spawn=_inline,
    )
    assert loader.current().pending


def test_request_threads_keep_the_previous_build_during_a_slow_download(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    loader = _warm_loader(store, tmp_path, clock)
    assert loader.warm().build_id == "2026-11-30"
    store.add_build("2026-12-07", FEATURES)
    release = threading.Event()
    started = threading.Event()

    def slow() -> None:
        started.set()
        assert release.wait(10.0)

    store.on_file = slow
    clock.now += 601.0
    began = time.monotonic()
    results: list[str | None] = []
    threads = [
        threading.Thread(target=lambda: results.append(loader.current().build_id)) for _ in range(5)
    ]
    for thread in threads:
        thread.start()
    assert started.wait(5.0)
    for thread in threads:
        thread.join(2.0)
    assert time.monotonic() - began < 2.0
    assert results == ["2026-11-30"] * 5
    release.set()
    _wait_for(lambda: loader.current().build_id == "2026-12-07")
    assert store.count("2026-12-07/summit_names.parquet") == 1


def test_concurrent_pinned_calls_download_the_file_once(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    loader = _warm_loader(store, tmp_path, clock)
    release = threading.Event()
    store.on_file = lambda: release.wait(10.0)
    checks = _checks(store, "2026-11-23")
    results: list[int] = []
    threads = [
        threading.Thread(target=lambda: results.append(len(loader.pinned("2026-11-23", **checks))))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    _wait_for(lambda: store.count("2026-11-23/summit_names.parquet") >= 1)
    release.set()
    for thread in threads:
        thread.join(5.0)
    assert results == [1, 1, 1, 1]
    assert store.count("2026-11-23/summit_names.parquet") == 1


def test_pinned_file_with_another_checksum_is_refused(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    tampered = write_summit_names(
        tmp_path / "other.parquet", [Feature(9, "Evil", "pass", 100.0, 0.0, None)]
    ).read_bytes()
    store.files["builds/2026-11-23/summit_names.parquet"] = tampered
    original = _checks(store, "2026-11-23")
    good = write_summit_names(tmp_path / "good.parquet", FEATURES).read_bytes()
    with pytest.raises(SummitNamesUnavailable):
        _loader(store, tmp_path, clock).pinned(
            "2026-11-23", sha256=hashlib.sha256(good).hexdigest(), size_bytes=len(good)
        )
    assert original["sha256"] != hashlib.sha256(good).hexdigest()
    assert not list((tmp_path / "cache").rglob("summit_names.parquet"))


def test_pinned_file_with_another_size_is_refused(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    checks = _checks(store, "2026-11-23")
    with pytest.raises(SummitNamesUnavailable):
        _loader(store, tmp_path, clock).pinned(
            "2026-11-23",
            sha256=str(checks["sha256"]),
            size_bytes=int(str(checks["size_bytes"])) - 1,
        )


def test_pointer_size_never_lifts_the_one_gib_cap(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    assert store.pointer is not None
    store.pointer["summit_names_size_bytes"] = 10 * 1024**3
    assert len(_loader(store, tmp_path, clock).current()) == 0
    assert store.count("summit_names.parquet") == 0


@pytest.mark.parametrize("size", [0, -5, True, "12", None])
def test_pointer_with_an_unusable_size_gives_no_features(
    store: FakeStore, tmp_path: Path, clock: Clock, size: object
) -> None:
    store.add_build("2026-11-30", FEATURES)
    assert store.pointer is not None
    store.pointer["summit_names_size_bytes"] = size
    assert len(_loader(store, tmp_path, clock).current()) == 0
    assert store.count("summit_names.parquet") == 0


def test_body_larger_than_the_pointer_size_is_cut_off(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    assert store.pointer is not None
    store.pointer["summit_names_size_bytes"] = 20
    assert len(_loader(store, tmp_path, clock).current()) == 0
    assert not list((tmp_path / "cache").rglob("*.tmp"))


def test_planted_cache_file_with_another_checksum_is_not_served(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    planted = write_summit_names(
        tmp_path / "cache" / "2026-11-30" / "summit_names.parquet",
        [Feature(9, "Planted", "pass", 100.0, 0.0, None)],
    )
    assert planted.is_file()
    names = _loader(store, tmp_path, clock).current()
    assert names.build_id == "2026-11-30"
    assert len(names) == 1
    assert store.count("2026-11-30/summit_names.parquet") == 1
    assert [f.name for f in names.near(46.0, 10.0, 5000.0)] == ["Colle Esempio"]


def test_cache_file_with_the_right_checksum_is_used_without_a_download(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    target = tmp_path / "cache" / "2026-11-30" / "summit_names.parquet"
    target.parent.mkdir(parents=True)
    target.write_bytes(store.files["builds/2026-11-30/summit_names.parquet"])
    assert len(_loader(store, tmp_path, clock).current()) == 1
    assert store.count("summit_names.parquet") == 0


def test_cache_directory_is_private(store: FakeStore, tmp_path: Path, clock: Clock) -> None:
    store.add_build("2026-11-30", FEATURES)
    cache = tmp_path / "cache"
    cache.mkdir(mode=0o755)
    _loader(store, tmp_path, clock).current()
    assert cache.stat().st_mode & 0o777 == 0o700
    assert (cache / "2026-11-30").stat().st_mode & 0o077 == 0


def test_cache_directory_of_another_user_is_not_used(
    store: FakeStore, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.add_build("2026-11-30", FEATURES)
    monkeypatch.setattr(os, "getuid", lambda: os.stat(tmp_path).st_uid + 1)
    assert len(_loader(store, tmp_path, clock).current()) == 0
    assert store.count("summit_names.parquet") == 0


def test_failed_downloads_of_the_current_build_back_off_exponentially(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES)
    store.fail_status = 500
    loader = _loader(store, tmp_path, clock)
    for _ in range(5):
        loader.current()
    assert store.count("summit_names.parquet") == 1
    clock.now += 61.0
    loader.current()
    assert store.count("summit_names.parquet") == 2
    clock.now += 61.0
    loader.current()
    assert store.count("summit_names.parquet") == 2
    clock.now += 60.0
    loader.current()
    assert store.count("summit_names.parquet") == 3
    store.fail_status = None
    clock.now += 601.0
    assert loader.current().build_id == "2026-11-23"


def test_a_failed_download_of_the_current_build_is_retried_after_the_backoff(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    store.fail_status = 503
    loader = _loader(store, tmp_path, clock)
    assert loader.current().pending
    store.fail_status = None
    clock.now += 30.0
    assert loader.current().pending
    clock.now += 31.0
    assert loader.current().build_id == "2026-11-30"


def test_unsupported_pointer_schema_version_gives_no_features(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    assert store.pointer is not None
    store.pointer["schema_version"] = 2
    names = _loader(store, tmp_path, clock).current()
    assert len(names) == 0
    assert not names.pending
    assert store.count("summit_names.parquet") == 0


def test_a_404_pointer_keeps_the_last_good_build(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    loader = _loader(store, tmp_path, clock)
    loader.current()
    store.pointer = None
    clock.now += 601.0
    assert loader.current().build_id == "2026-11-30"


class _SlowBody(httpx.SyncByteStream):
    def __init__(self, clock: Clock, step_s: float, data: bytes) -> None:
        self._clock = clock
        self._step_s = step_s
        self._data = data

    def __iter__(self):  # type: ignore[no-untyped-def]
        for start in range(0, len(self._data), 8):
            self._clock.now += self._step_s
            yield self._data[start : start + 8]


def test_a_pointer_read_that_passes_the_total_deadline_keeps_the_last_pointer(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    inner = store.transport()
    slow = {"on": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if slow["on"] and str(request.url).endswith("current.json"):
            return httpx.Response(
                200, stream=_SlowBody(clock, 1.0, json.dumps(store.pointer).encode())
            )
        return inner.handle_request(request)

    loader = SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=httpx.MockTransport(handler),
        clock=clock,
        spawn=_inline,
    )
    assert loader.current().build_id == "2026-11-30"
    slow["on"] = True
    store.add_build("2026-12-07", FEATURES)
    clock.now += 601.0
    assert loader.current().build_id == "2026-11-30"
    assert store.count("2026-12-07/summit_names.parquet") == 0


def test_a_download_that_passes_its_total_deadline_is_dropped(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    inner = store.transport()

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("summit_names.parquet"):
            data = store.files["builds/2026-11-30/summit_names.parquet"]
            return httpx.Response(200, stream=_SlowBody(clock, 5.0, data))
        return inner.handle_request(request)

    loader = SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=httpx.MockTransport(handler),
        clock=clock,
        spawn=_inline,
    )
    assert len(loader.current()) == 0
    assert not list((tmp_path / "cache").rglob("*.tmp"))
    assert not list((tmp_path / "cache").rglob("summit_names.parquet"))


def test_current_pin_carries_the_build_and_the_checks_of_the_served_file(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    loader = _loader(store, tmp_path, clock)
    assert loader.current_pin() is not None
    pin = loader.current_pin()
    assert pin is not None
    assert pin.build_id == "2026-11-30"
    assert {"sha256": pin.sha256, "size_bytes": pin.size_bytes} == _checks(store, "2026-11-30")


def test_warm_loads_the_current_build_in_the_calling_thread(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    names = _warm_loader(store, tmp_path, clock).warm()
    assert names.build_id == "2026-11-30"
    assert names.source_path is not None
    assert names.source_path.is_file()


def test_empty_names_are_not_pending_without_a_base_url(tmp_path: Path) -> None:
    names = summit_names_loader("", cache_dir=tmp_path / "c").current()
    assert isinstance(names, SummitNames)
    assert not names.pending


def test_planted_cache_file_of_the_same_size_is_not_served(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    planted = write_summit_names(
        tmp_path / "cache" / "2026-11-30" / "summit_names.parquet",
        [Feature(1, "Colle Esempi0", "pass", 100.0, 0.0, 2100.0)],
    )
    assert planted.stat().st_size == len(store.files["builds/2026-11-30/summit_names.parquet"])
    names = _loader(store, tmp_path, clock).current()
    assert [f.name for f in names.near(46.0, 10.0, 5000.0)] == ["Colle Esempio"]
    assert store.count("2026-11-30/summit_names.parquet") == 1


def test_a_pointer_with_a_build_id_the_render_pin_rejects_is_ignored(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("latest", FEATURES)
    loader = _loader(store, tmp_path, clock)
    names = loader.current()
    assert len(names) == 0
    assert not names.pending
    assert loader.current_pin() is None
    assert store.count("summit_names.parquet") == 0


def test_a_pinned_file_that_fails_with_a_server_error_is_unavailable_not_empty(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    store.fail_status = 500
    with pytest.raises(SummitNamesUnavailable):
        _loader(store, tmp_path, clock).pinned("2026-11-23", **_checks(store, "2026-11-23"))


def _down(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("down", request=request)


def _offline_loader(tmp_path: Path, clock: Clock) -> SummitNamesLoader:
    return SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=httpx.MockTransport(_down),
        clock=clock,
        spawn=_inline,
    )


def test_a_verified_local_build_serves_while_the_store_is_down(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    _loader(store, tmp_path, clock).current()
    loader = _offline_loader(tmp_path, clock)
    names = loader.current()
    assert names.build_id == "2026-11-30"
    assert not names.pending
    assert len(names) == 1
    pin = loader.current_pin()
    assert pin is not None
    assert {"sha256": pin.sha256, "size_bytes": pin.size_bytes} == _checks(store, "2026-11-30")


def test_the_newest_verified_local_build_is_the_one_served(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    loader = _loader(store, tmp_path, clock)
    for build_id in ("2026-11-23", "2026-11-30", "2026-11-30-2"):
        store.add_build(build_id, FEATURES)
        loader.current()
        clock.now += 601.0
    store.add_build("2026-11-09", FEATURES, publish=False)
    loader.pinned("2026-11-09", **_checks(store, "2026-11-09"))
    assert _offline_loader(tmp_path, clock).current().build_id == "2026-11-30-2"


def test_a_local_file_that_fails_its_recorded_checks_is_not_served_offline(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    _loader(store, tmp_path, clock).current()
    target = tmp_path / "cache" / "2026-11-30" / "summit_names.parquet"
    write_summit_names(target, [Feature(9, "Planted", "pass", 100.0, 0.0, None)])
    assert _offline_loader(tmp_path, clock).current().pending


def test_the_store_going_down_after_start_does_not_drop_the_local_build(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    _loader(store, tmp_path, clock).current()
    loader = SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=store.transport(),
        clock=clock,
        spawn=_inline,
    )
    store.pointer = None
    assert loader.current().build_id == "2026-11-30"
    assert store.count("summit_names.parquet") == 1


def test_a_pinned_file_that_answers_403_is_missing_like_a_404(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    store.fail_status = 403
    with pytest.raises(SummitNamesMissing):
        _loader(store, tmp_path, clock).pinned("2026-11-23", **_checks(store, "2026-11-23"))


def test_a_403_on_the_pointer_keeps_the_names_pending(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    original = store.transport()

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("current.json"):
            return httpx.Response(403)
        return original.handle_request(request)

    loader = SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=httpx.MockTransport(handler),
        clock=clock,
        spawn=_inline,
    )
    assert loader.current().pending


def _orphan_record(tmp_path: Path, store: FakeStore, build_id: str) -> Path:
    store.add_build(build_id, FEATURES, publish=False)
    folder = tmp_path / "cache" / build_id
    folder.mkdir(parents=True)
    (folder / "verified.json").write_text(json.dumps(_checks(store, build_id)))
    return folder


def _idle_loader(store: FakeStore, tmp_path: Path, clock: Clock) -> SummitNamesLoader:
    return SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=store.transport(),
        clock=clock,
        spawn=lambda task: None,
    )


def test_adopting_a_local_build_never_downloads_a_file_that_is_gone(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    _orphan_record(tmp_path, store, "2026-11-30")
    _orphan_record(tmp_path, store, "2026-11-23")
    store.on_file = lambda: time.sleep(3)
    started = time.monotonic()
    names = _idle_loader(store, tmp_path, clock).current()
    assert time.monotonic() - started < 1.0
    assert names.pending
    assert store.count("summit_names.parquet") == 0


def test_a_cached_file_that_fails_its_check_is_deleted_with_its_record(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    _loader(store, tmp_path, clock).current()
    folder = tmp_path / "cache" / "2026-11-30"
    write_summit_names(
        folder / "summit_names.parquet", [Feature(9, "Planted", "pass", 1.0, 0.0, None)]
    )
    _idle_loader(store, tmp_path, clock).current()
    assert not (folder / "summit_names.parquet").exists()
    assert not (folder / "verified.json").exists()


def test_pruning_removes_folders_that_have_no_file(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    orphan = _orphan_record(tmp_path, store, "2026-11-09")
    store.add_build("2026-11-30", FEATURES)
    _loader(store, tmp_path, clock).current()
    assert not orphan.exists()
    assert _build_dirs(tmp_path) == ["2026-11-30"]


class FlakyFile:
    def __init__(self, store: FakeStore, failures: int, status: int = 500) -> None:
        self.remaining = failures
        self.status = status
        self.store = store
        store.on_file = self._maybe_fail

    def _maybe_fail(self) -> None:
        if self.remaining > 0:
            self.remaining -= 1
            self.store.fail_status = self.status
        else:
            self.store.fail_status = None


def _pausing_loader(
    store: FakeStore, tmp_path: Path, clock: Clock, pauses: list[float]
) -> SummitNamesLoader:
    return SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=store.transport(),
        clock=clock,
        spawn=_inline,
        sleep=pauses.append,
    )


def test_a_pinned_load_retries_a_server_error_with_short_pauses(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    FlakyFile(store, failures=2)
    pauses: list[float] = []
    names = _pausing_loader(store, tmp_path, clock, pauses).pinned(
        "2026-11-23", **_checks(store, "2026-11-23")
    )
    assert len(names) == 1
    assert pauses == [1.0, 2.0]
    assert store.count("summit_names.parquet") == 3


def test_a_pinned_load_gives_up_after_three_attempts_with_a_clear_message(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    store.fail_status = 500
    pauses: list[float] = []
    loader = _pausing_loader(store, tmp_path, clock, pauses)
    with pytest.raises(SummitNamesUnavailable) as caught:
        loader.pinned("2026-11-23", **_checks(store, "2026-11-23"))
    assert str(caught.value) == "Summit Names data is temporarily unavailable; try the render again"
    assert store.count("summit_names.parquet") == 3
    assert pauses == [1.0, 2.0]


def test_a_pinned_load_inside_the_backoff_window_still_makes_a_request(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    store.fail_status = 500
    loader = _pausing_loader(store, tmp_path, clock, [])
    checks = _checks(store, "2026-11-23")
    with pytest.raises(SummitNamesUnavailable):
        loader.pinned("2026-11-23", **checks)
    store.fail_status = None
    assert len(loader.pinned("2026-11-23", **checks)) == 1


def test_a_missing_pinned_file_is_not_retried(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    del store.files["builds/2026-11-23/summit_names.parquet"]
    pauses: list[float] = []
    with pytest.raises(SummitNamesMissing):
        _pausing_loader(store, tmp_path, clock, pauses).pinned(
            "2026-11-23", sha256="a" * 64, size_bytes=10
        )
    assert pauses == []
    assert store.count("summit_names.parquet") == 1


def test_current_does_not_retry_inside_the_loader(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    store.add_build("2026-11-30", FEATURES)
    store.fail_status = 500
    pauses: list[float] = []
    assert _pausing_loader(store, tmp_path, clock, pauses).current().pending
    assert pauses == []
    assert store.count("summit_names.parquet") == 1


@pytest.mark.parametrize(("stall", "attempts"), [(59.0, 2), (119.0, 1)])
def test_a_pinned_load_stops_trying_at_one_overall_deadline(
    store: FakeStore, tmp_path: Path, clock: Clock, stall: float, attempts: int
) -> None:
    store.add_build("2026-11-23", FEATURES, publish=False)
    store.fail_status = 500

    def slow() -> None:
        clock.now += stall

    def sleep(seconds: float) -> None:
        clock.now += seconds

    store.on_file = slow
    loader = SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=store.transport(),
        clock=clock,
        spawn=_inline,
        sleep=sleep,
    )
    start = clock.now
    with pytest.raises(SummitNamesUnavailable):
        loader.pinned("2026-11-23", **_checks(store, "2026-11-23"))
    assert store.count("summit_names.parquet") == attempts
    assert clock.now - start <= 120.0


def test_a_local_build_in_a_cache_dir_of_another_user_is_not_adopted(
    store: FakeStore, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.add_build("2026-11-30", FEATURES)
    assert _loader(store, tmp_path, clock).current().build_id == "2026-11-30"
    monkeypatch.setattr(os, "getuid", lambda: os.stat(tmp_path).st_uid + 1)

    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    fresh = SummitNamesLoader(
        BASE,
        cache_dir=tmp_path / "cache",
        transport=httpx.MockTransport(down),
        clock=clock,
        spawn=lambda task: None,
    )
    assert fresh.current().build_id is None
