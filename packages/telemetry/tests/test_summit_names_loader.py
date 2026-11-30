from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest
from summit_support import Feature, write_summit_names
from trip_telemetry import SummitNamesLoader, summit_names_loader

BASE = "https://trails.example.test/marked-trails"
FEATURES = [Feature(1, "Colle Esempio", "pass", 100.0, 0.0, 2100.0)]


class FakeStore:
    """In-memory trail store behind an httpx mock transport that counts requests."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.files: dict[str, bytes] = {}
        self.pointer: dict[str, object] | None = None
        self.requests: list[str] = []

    def add_build(self, build_id: str, features: list[Feature], *, publish: bool = True) -> None:
        path = write_summit_names(
            self.tmp_path / "store" / build_id / "summit_names.parquet", features
        )
        data = path.read_bytes()
        self.files[f"builds/{build_id}/summit_names.parquet"] = data
        if publish:
            self.pointer = {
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


@pytest.fixture
def clock() -> Clock:
    return Clock()


def _loader(store: FakeStore, tmp_path: Path, clock: Clock, base: str = BASE) -> SummitNamesLoader:
    return SummitNamesLoader(
        base, cache_dir=tmp_path / "cache", transport=store.transport(), clock=clock
    )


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
        "", cache_dir=tmp_path / "cache", transport=store.transport(), clock=clock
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


def test_only_current_and_previous_files_stay_on_disk(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    loader = _loader(store, tmp_path, clock)
    for build_id in ("2026-11-02", "2026-11-09", "2026-11-16"):
        store.add_build(build_id, FEATURES)
        loader.current()
        clock.now += 601.0
    kept = sorted(p.parent.name for p in (tmp_path / "cache").rglob("summit_names.parquet"))
    assert kept == ["2026-11-09", "2026-11-16"]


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
    names = _loader(store, tmp_path, clock).pinned("2026-11-23")
    assert names.build_id == "2026-11-23"
    assert len(names) == 1
    assert store.count("current.json") == 0


def test_pinned_build_without_a_file_gives_no_features(
    store: FakeStore, tmp_path: Path, clock: Clock
) -> None:
    names = _loader(store, tmp_path, clock).pinned("2026-11-23")
    assert names.build_id is None
    assert len(names) == 0


@pytest.mark.parametrize("build_id", ["../x", "a/b", "", "2026-11-23/../../x", ".."])
def test_pinned_build_id_with_path_characters_is_refused(
    store: FakeStore, tmp_path: Path, clock: Clock, build_id: str
) -> None:
    names = _loader(store, tmp_path, clock).pinned(build_id)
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
