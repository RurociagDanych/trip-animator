import math

import pytest
from pydantic import ValidationError
from trip_telemetry import PhotoCardPosition, RenderSpecV2

POSITIONS = [
    "auto",
    "top-left",
    "top-center",
    "top-right",
    "bottom-left",
    "bottom-center",
    "bottom-right",
]


def test_defaults() -> None:
    spec = RenderSpecV2()
    assert spec.photo_card_scale == 1.0
    assert spec.photo_card_position == "auto"


def test_empty_payload_loads_defaults() -> None:
    spec = RenderSpecV2.model_validate({})
    assert spec.photo_card_scale == 1.0
    assert spec.photo_card_position == "auto"


@pytest.mark.parametrize("value", [0.75, 1.0, 1.35, 1.75])
def test_scale_accepts_and_round_trips(value: float) -> None:
    spec = RenderSpecV2(photo_card_scale=value)
    restored = RenderSpecV2.model_validate(spec.model_dump())
    assert restored.photo_card_scale == value


@pytest.mark.parametrize("value", [0.74, 1.76, 0, -1, math.nan, math.inf, -math.inf])
def test_scale_rejects_invalid(value: float) -> None:
    with pytest.raises(ValidationError):
        RenderSpecV2(photo_card_scale=value)


@pytest.mark.parametrize("value", POSITIONS)
def test_position_accepts_and_round_trips(value: str) -> None:
    spec = RenderSpecV2.model_validate({"photo_card_position": value})
    restored = RenderSpecV2.model_validate(spec.model_dump())
    assert restored.photo_card_position == value


@pytest.mark.parametrize("value", ["center", "top", "", None, 1, "TOP-LEFT"])
def test_position_rejects_invalid(value: object) -> None:
    with pytest.raises(ValidationError):
        RenderSpecV2.model_validate({"photo_card_position": value})


def test_position_type_exported() -> None:
    assert PhotoCardPosition is not None
