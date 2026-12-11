from pathlib import Path

import pytest
import yaml
from trip_telemetry import analytics

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_spatial_connection_uses_configured_extension_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TRIP_DUCKDB_EXTENSION_DIRECTORY", str(tmp_path))
    captured: dict[str, object] = {}
    real_connect = analytics.duckdb.connect

    def _connect(*args: object, **kwargs: object) -> object:
        captured.update(kwargs)
        kwargs.pop("config", None)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(analytics.duckdb, "connect", _connect)
    con = analytics._connect_duckdb_with_spatial()
    con.close()
    assert captured["config"] == {"extension_directory": str(tmp_path)}


def test_spatial_connection_keeps_duckdb_default_without_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TRIP_DUCKDB_EXTENSION_DIRECTORY", raising=False)
    con = analytics._connect_duckdb_with_spatial()
    try:
        directory = con.execute("SELECT current_setting('extension_directory')").fetchone()
    finally:
        con.close()
    assert directory is not None


def test_dbt_profile_reads_the_extension_directory_variable() -> None:
    profile = yaml.safe_load((REPO_ROOT / "dbt" / "profiles.yml").read_text(encoding="utf-8"))
    options = profile["trip_telemetry_duckdb"]["outputs"]["dev"]["config_options"]
    assert "TRIP_DUCKDB_EXTENSION_DIRECTORY" in options["extension_directory"]
