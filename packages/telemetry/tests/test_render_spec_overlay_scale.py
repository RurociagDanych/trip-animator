import math

import pytest
from pydantic import ValidationError
from trip_telemetry import RenderSpecV2

SCALE_FIELDS = ["chapter_card_scale"]


@pytest.mark.parametrize("field", SCALE_FIELDS)
def test_overlay_scale_defaults_to_one(field: str) -> None:
    assert getattr(RenderSpecV2(), field) == 1.0


@pytest.mark.parametrize("field", SCALE_FIELDS)
def test_stored_spec_without_overlay_scale_loads_with_default(field: str) -> None:
    spec = RenderSpecV2.model_validate({"version": 2, "show_chapter_cards": True})
    assert getattr(spec, field) == 1.0


@pytest.mark.parametrize("field", SCALE_FIELDS)
@pytest.mark.parametrize("value", [0.5, 1.0, 1.7, 2.0])
def test_overlay_scale_accepts_values_inside_bounds(field: str, value: float) -> None:
    spec = RenderSpecV2.model_validate({field: value})
    assert getattr(spec, field) == value
    assert getattr(RenderSpecV2.model_validate(spec.model_dump(mode="json")), field) == value


@pytest.mark.parametrize("field", SCALE_FIELDS)
@pytest.mark.parametrize("value", [0.49, 2.01, 0.0, -1.0, math.nan, math.inf])
def test_overlay_scale_rejects_values_outside_bounds(field: str, value: float) -> None:
    with pytest.raises(ValidationError):
        RenderSpecV2.model_validate({field: value})


def test_chapter_card_position_defaults_to_bottom() -> None:
    assert RenderSpecV2().chapter_card_position == "bottom"


@pytest.mark.parametrize("value", ["top", "bottom"])
def test_chapter_card_position_accepts_edges(value: str) -> None:
    spec = RenderSpecV2.model_validate({"chapter_card_position": value})
    assert spec.chapter_card_position == value
    assert RenderSpecV2.model_validate(spec.model_dump(mode="json")).chapter_card_position == value


@pytest.mark.parametrize("value", ["auto", "left", "", None, 1])
def test_chapter_card_position_rejects_other_values(value: object) -> None:
    with pytest.raises(ValidationError):
        RenderSpecV2.model_validate({"chapter_card_position": value})


def test_climb_callout_scale_defaults_and_backward_compat() -> None:
    assert RenderSpecV2().climb_callout_scale == pytest.approx(1.0)
    assert RenderSpecV2.model_validate({}).climb_callout_scale == pytest.approx(1.0)


@pytest.mark.parametrize("value", [0.75, 1.0, 1.35, 2.0])
def test_climb_callout_scale_accepts_values_inside_bounds(value: float) -> None:
    spec = RenderSpecV2.model_validate({"climb_callout_scale": value})
    assert spec.climb_callout_scale == pytest.approx(value)
    assert RenderSpecV2.model_validate(
        spec.model_dump(mode="json")
    ).climb_callout_scale == pytest.approx(value)


@pytest.mark.parametrize("value", [0.74, 2.01, 0.0, -1.0, math.nan, math.inf, -math.inf])
def test_climb_callout_scale_rejects_values_outside_bounds(value: float) -> None:
    with pytest.raises(ValidationError):
        RenderSpecV2.model_validate({"climb_callout_scale": value})
