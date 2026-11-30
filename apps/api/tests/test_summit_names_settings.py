from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from trip_api import main as api_main
from trip_api import summit_names as api_summit_names
from trip_api.config import Settings
from trip_telemetry import clear_summit_names_loaders

if TYPE_CHECKING:
    from conftest import HarnessFactory


def test_source_reads_the_configured_base_and_resolves_a_root_relative_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_summit_names_loaders()
    monkeypatch.setenv("TRIP_SUMMIT_NAMES_CACHE_DIR", str(tmp_path))
    settings = Settings(
        marked_trails_base_url="/tiles/marked-trails/", render_base_url="http://web.test/"
    )

    loader = api_summit_names.summit_names_source(settings)

    assert loader._base == "http://web.test/tiles/marked-trails"
    assert loader._cache_dir == tmp_path
    assert api_summit_names.summit_names_source(settings) is loader


def test_source_without_a_base_url_has_no_names() -> None:
    clear_summit_names_loaders()
    settings = Settings(marked_trails_base_url="")

    names = api_summit_names.current_summit_names(settings)

    assert names.build_id is None
    assert not names.pending
    assert api_summit_names.current_summit_names_pin(settings) is None


def test_default_cache_folder_is_per_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_summit_names_loaders()
    monkeypatch.delenv("TRIP_SUMMIT_NAMES_CACHE_DIR", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    settings = Settings(marked_trails_base_url="https://trails.example.test/mt")

    loader = api_summit_names.summit_names_source(settings)

    assert loader._cache_dir == tmp_path / "trip-animator" / "summit-names" / "api"


def test_startup_starts_loading_the_summit_names(
    make_harness: HarnessFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(api_main, "current_summit_names", lambda cfg: calls.append(cfg))
    harness = make_harness()

    with TestClient(harness.app):
        pass

    assert len(calls) == 1
