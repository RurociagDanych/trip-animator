"""Summit Names of the Marked Trails build the API is configured to read."""

from __future__ import annotations

from trip_telemetry import SummitNames, SummitNamesLoader, summit_names_loader

from trip_api.config import Settings, get_settings


def summit_names_source(settings: Settings | None = None) -> SummitNamesLoader:
    """Process-wide loader for `MARKED_TRAILS_BASE_URL`."""
    cfg = settings or get_settings()
    return summit_names_loader(
        cfg.marked_trails_base_url, render_origin=cfg.render_base_url, service="api"
    )


def current_summit_names(settings: Settings | None = None) -> SummitNames:
    """Summit Names of the current build; no features when there is no base URL or build."""
    return summit_names_source(settings).current()
