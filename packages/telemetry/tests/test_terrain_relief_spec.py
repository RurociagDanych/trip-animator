from __future__ import annotations

from trip_telemetry.schemas import RenderSpecV2


def test_terrain_relief_defaults_off_on_standard_styles() -> None:
    spec = RenderSpecV2()
    assert spec.show_contour_lines is False
    assert spec.show_hillshade is False


def test_legacy_topo_relief_defaults_hillshade_on_and_allows_explicit_off() -> None:
    legacy = RenderSpecV2.model_validate({"map_style": "topo-relief"})
    assert legacy.show_hillshade is True
    assert legacy.show_contour_lines is False

    constructed = RenderSpecV2(map_style="topo-relief")
    assert constructed.show_hillshade is True
    assert constructed.show_contour_lines is False

    explicit_none = RenderSpecV2.model_validate(
        {"map_style": "topo-relief", "show_hillshade": None}
    )
    assert explicit_none.show_hillshade is True
    assert explicit_none.show_contour_lines is False

    explicit_off = RenderSpecV2.model_validate(
        {"map_style": "topo-relief", "show_hillshade": False, "show_contour_lines": True}
    )
    assert explicit_off.show_hillshade is False
    assert explicit_off.show_contour_lines is True

    constructed_off = RenderSpecV2(
        map_style="topo-relief", show_hillshade=False, show_contour_lines=True
    )
    assert constructed_off.show_hillshade is False
    assert constructed_off.show_contour_lines is True


def test_terrain_relief_round_trips_through_json_dump() -> None:
    spec = RenderSpecV2(map_style="dark", show_contour_lines=True, show_hillshade=True)
    dumped = spec.model_dump(mode="json")
    assert dumped["show_contour_lines"] is True
    assert dumped["show_hillshade"] is True
    reloaded = RenderSpecV2.model_validate(dumped)
    assert reloaded.show_contour_lines is True
    assert reloaded.show_hillshade is True
