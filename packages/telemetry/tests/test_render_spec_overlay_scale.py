import math

import pytest
from pydantic import ValidationError
from trip_telemetry import RenderSpecV2

SCALE_FIELDS = ["elevation_chart_scale", "chapter_card_scale"]


@pytest.mark.parametrize("field", SCALE_FIELDS)
def test_overlay_scale_defaults_to_one(field: str) -> None:
    assert getattr(RenderSpecV2(), field) == 1.0


@pytest.mark.parametrize("field", SCALE_FIELDS)
def test_stored_spec_without_overlay_scale_loads_with_default(field: str) -> None:
    spec = RenderSpecV2.model_validate({"version": 2, "elevation_chart_overlay": True})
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
