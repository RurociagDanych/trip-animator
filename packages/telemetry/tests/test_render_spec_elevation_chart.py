import math
from typing import Any

import pytest
from pydantic import ValidationError
from trip_telemetry import RenderSpecV2, StatisticsPanelConfig


def _panels(spec: RenderSpecV2) -> list[dict[str, Any]]:
    return [
        {
            "position": panel.position,
            "chart": panel.elevation_chart,
            "scale": panel.elevation_chart_scale,
            "side": panel.elevation_chart_side,
        }
        for panel in spec.statistics_panels
    ]


def test_panel_chart_defaults_to_off_on_the_right_at_scale_one() -> None:
    panel = StatisticsPanelConfig()
    assert (panel.elevation_chart, panel.elevation_chart_side, panel.elevation_chart_scale) == (
        False,
        "right",
        1.0,
    )


@pytest.mark.parametrize("value", [0.5, 1.0, 1.7, 2.0])
def test_panel_chart_scale_accepts_values_inside_bounds(value: float) -> None:
    panel = StatisticsPanelConfig(elevation_chart=True, elevation_chart_scale=value)
    assert panel.elevation_chart_scale == value


@pytest.mark.parametrize("value", [0.49, 2.01, 0.0, -1.0, math.nan, math.inf])
def test_panel_chart_scale_rejects_values_outside_bounds(value: float) -> None:
    with pytest.raises(ValidationError):
        StatisticsPanelConfig(elevation_chart=True, elevation_chart_scale=value)


def test_panel_chart_side_rejects_unknown_values() -> None:
    with pytest.raises(ValidationError):
        StatisticsPanelConfig.model_validate({"elevation_chart_side": "center"})


def test_render_spec_no_longer_declares_the_floating_chart_fields() -> None:
    dumped = RenderSpecV2().model_dump()
    assert "elevation_chart_overlay" not in dumped
    assert "elevation_chart_scale" not in dumped


def test_legacy_chart_moves_to_the_bottom_panel() -> None:
    spec = RenderSpecV2.model_validate(
        {
            "elevation_chart_overlay": True,
            "elevation_chart_scale": 1.5,
            "statistics_panels": [{"position": "top"}, {"position": "bottom"}],
        }
    )
    assert _panels(spec) == [
        {"position": "top", "chart": False, "scale": 1.0, "side": "right"},
        {"position": "bottom", "chart": True, "scale": 1.5, "side": "right"},
    ]


def test_legacy_chart_moves_to_the_first_panel_when_there_is_no_bottom_panel() -> None:
    spec = RenderSpecV2.model_validate(
        {
            "elevation_chart_overlay": True,
            "elevation_chart_scale": 0.7,
            "statistics_panels": [{"position": "top"}, {"position": "left"}],
        }
    )
    assert [panel["chart"] for panel in _panels(spec)] == [True, False]
    assert spec.statistics_panels[0].elevation_chart_scale == 0.7


def test_legacy_chart_on_a_spec_with_the_default_panel_lands_in_the_top_panel() -> None:
    spec = RenderSpecV2.model_validate({"version": 2, "elevation_chart_overlay": True})
    assert _panels(spec) == [{"position": "top", "chart": True, "scale": 1.0, "side": "right"}]


def test_legacy_chart_moves_into_the_panel_of_the_legacy_single_panel_field() -> None:
    spec = RenderSpecV2.model_validate(
        {
            "elevation_chart_overlay": True,
            "elevation_chart_scale": 2.0,
            "statistics_panel": {"position": "bottom", "metrics": ["speed"]},
        }
    )
    assert _panels(spec) == [{"position": "bottom", "chart": True, "scale": 2.0, "side": "right"}]


def test_legacy_chart_skips_side_panels_when_choosing_the_first_panel() -> None:
    spec = RenderSpecV2.model_validate(
        {
            "elevation_chart_overlay": True,
            "statistics_panels": [{"position": "left"}, {"position": "top"}],
        }
    )
    assert [panel["chart"] for panel in _panels(spec)] == [False, True]


def test_legacy_chart_is_dropped_when_every_panel_is_on_a_side() -> None:
    spec = RenderSpecV2.model_validate(
        {
            "elevation_chart_overlay": True,
            "statistics_panels": [{"position": "left"}, {"position": "right"}],
        }
    )
    assert not any(panel.elevation_chart for panel in spec.statistics_panels)


def test_legacy_chart_prefers_a_drawn_panel_over_a_disabled_bottom_panel() -> None:
    spec = RenderSpecV2.model_validate(
        {
            "elevation_chart_overlay": True,
            "statistics_panels": [{"position": "top"}, {"position": "bottom", "enabled": False}],
        }
    )
    assert [panel["chart"] for panel in _panels(spec)] == [True, False]


@pytest.mark.parametrize(
    "panels",
    [
        [{"position": "bottom", "enabled": False}],
        [{"position": "top", "enabled": False}, {"position": "bottom", "enabled": False}],
        [{"position": "bottom", "enabled": False}, {"position": "left"}],
    ],
)
def test_legacy_chart_is_dropped_when_no_top_or_bottom_panel_is_enabled(
    panels: list[dict[str, Any]],
) -> None:
    spec = RenderSpecV2.model_validate(
        {"elevation_chart_overlay": True, "elevation_chart_scale": 1.5, "statistics_panels": panels}
    )
    assert not any(panel.elevation_chart for panel in spec.statistics_panels)
    assert all(panel.elevation_chart_scale == 1.0 for panel in spec.statistics_panels)


_EMPTY_METRICS_PANEL_PAIRS: list[tuple[list[dict[str, Any]], int]] = [
    ([{"position": "top"}, {"position": "bottom", "metrics": []}], 1),
    ([{"position": "top", "metrics": []}, {"position": "bottom", "enabled": False}], 0),
    (
        [
            {"position": "top", "metrics": []},
            {"position": "bottom", "enabled": False, "metrics": []},
        ],
        0,
    ),
    ([{"position": "bottom", "enabled": False}, {"position": "top", "metrics": []}], 1),
    ([{"position": "bottom", "metrics": []}, {"position": "top"}], 0),
    (
        [
            {"position": "bottom", "enabled": False, "metrics": []},
            {"position": "top", "metrics": []},
        ],
        1,
    ),
]


@pytest.mark.parametrize("legacy_scale", [None, 0.5, 1.7])
@pytest.mark.parametrize(("panels", "holder"), _EMPTY_METRICS_PANEL_PAIRS)
def test_legacy_chart_counts_a_panel_with_no_metrics_as_drawn(
    panels: list[dict[str, Any]], holder: int, legacy_scale: float | None
) -> None:
    payload: dict[str, Any] = {"statistics_panels": panels, "elevation_chart_overlay": True}
    if legacy_scale is not None:
        payload["elevation_chart_scale"] = legacy_scale
    spec = RenderSpecV2.model_validate(payload)
    assert [panel.elevation_chart for panel in spec.statistics_panels] == [
        index == holder for index in range(len(panels))
    ]
    assert spec.statistics_panels[holder].elevation_chart_scale == (legacy_scale or 1.0)


def test_legacy_scale_without_the_overlay_flag_is_discarded() -> None:
    spec = RenderSpecV2.model_validate({"elevation_chart_scale": 1.8})
    assert not spec.statistics_panels[0].elevation_chart
    assert spec.statistics_panels[0].elevation_chart_scale == 1.0


def test_legacy_chart_is_discarded_when_a_panel_already_holds_the_chart() -> None:
    spec = RenderSpecV2.model_validate(
        {
            "elevation_chart_overlay": True,
            "elevation_chart_scale": 2.0,
            "statistics_panels": [
                {"position": "top"},
                {"position": "bottom", "elevation_chart": True, "elevation_chart_scale": 0.6},
            ],
        }
    )
    assert _panels(spec) == [
        {"position": "top", "chart": False, "scale": 1.0, "side": "right"},
        {"position": "bottom", "chart": True, "scale": 0.6, "side": "right"},
    ]


def test_migrated_spec_round_trips_without_the_legacy_fields() -> None:
    spec = RenderSpecV2.model_validate(
        {"elevation_chart_overlay": True, "elevation_chart_scale": 1.5}
    )
    dumped = spec.model_dump(mode="json")
    assert "elevation_chart_overlay" not in dumped
    assert RenderSpecV2.model_validate(dumped) == spec


def test_legacy_scale_outside_bounds_is_rejected_when_it_moves_to_a_panel() -> None:
    with pytest.raises(ValidationError):
        RenderSpecV2.model_validate({"elevation_chart_overlay": True, "elevation_chart_scale": 3.0})


def test_two_panels_with_a_chart_are_rejected() -> None:
    with pytest.raises(ValidationError, match="at most one"):
        RenderSpecV2.model_validate(
            {
                "statistics_panels": [
                    {"position": "top", "elevation_chart": True},
                    {"position": "bottom", "elevation_chart": True},
                ]
            }
        )


@pytest.mark.parametrize("position", ["left", "right"])
def test_chart_on_a_side_panel_is_rejected(position: str) -> None:
    with pytest.raises(ValidationError, match="top or bottom"):
        RenderSpecV2.model_validate(
            {"statistics_panels": [{"position": position, "elevation_chart": True}]}
        )
