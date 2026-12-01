"""Summit Names of the Marked Trails build the API is configured to read."""

from __future__ import annotations

from trip_telemetry import (
    SUMMIT_NAMES_PIN_KEY,
    SummitNames,
    SummitNamesLoader,
    SummitNamesPin,
    summit_names_loader,
)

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


def current_summit_names_pin(settings: Settings | None = None) -> SummitNamesPin | None:
    """Pin of the build the editor is served now, or None while there is none."""
    return summit_names_source(settings).current_pin()


def spec_json_with_summit_names_pin(
    spec_json: dict[str, object], pin: SummitNamesPin | None
) -> dict[str, object]:
    """Return the stored render spec with the pin, replacing anything a client sent."""
    stored = {k: v for k, v in spec_json.items() if k != SUMMIT_NAMES_PIN_KEY}
    if pin is not None:
        stored[SUMMIT_NAMES_PIN_KEY] = pin.model_dump(mode="json")
    return stored
