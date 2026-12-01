from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES = {
    "api": "Dockerfile.api",
    "ingest": "Dockerfile.api",
    "worker": "Dockerfile.worker",
    "airflow": "Dockerfile.airflow",
}


def _compose() -> dict[str, Any]:
    return dict(yaml.safe_load((REPO_ROOT / "infra" / "compose.yaml").read_text(encoding="utf-8")))


@pytest.mark.parametrize("service", sorted(SERVICES))
def test_service_keeps_its_summit_names_cache_on_a_named_volume(service: str) -> None:
    compose = _compose()
    spec = compose["services"][service]
    cache_dir = spec["environment"]["TRIP_SUMMIT_NAMES_CACHE_DIR"]
    mounts = [v for v in spec["volumes"] if v.startswith("summit_names_cache:")]
    assert mounts == ["summit_names_cache:/data/summit-names"]
    assert cache_dir == f"/data/summit-names/{service}"
    assert "summit_names_cache" in compose["volumes"]
    assert not any(t.startswith("/data/summit-names") for t in spec.get("tmpfs", []))


@pytest.mark.parametrize("dockerfile", sorted(set(SERVICES.values())))
def test_image_creates_the_cache_mount_point_for_the_app_user(dockerfile: str) -> None:
    text = (REPO_ROOT / "infra" / "docker" / dockerfile).read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if "/data/summit-names" in line]
    assert any("mkdir" in line for line in lines)
    assert any("chown" in line and "10001:10001" in line for line in lines)
