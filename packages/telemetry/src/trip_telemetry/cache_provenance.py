"""Shared Silver provenance and trim-bound validators for stage cache payloads."""

from __future__ import annotations

import math
from typing import Any


def trim_values_match(cached_val: Any, expected_val: float | None) -> bool:
    """Return whether a cached trim bound matches the expected trim bound."""
    if cached_val is None and expected_val is None:
        return True
    if cached_val is None or expected_val is None:
        return False
    if isinstance(cached_val, bool) or isinstance(expected_val, bool):
        return False
    if not isinstance(cached_val, (int, float)) or not isinstance(expected_val, (int, float)):
        return False
    cached_f = float(cached_val)
    expected_f = float(expected_val)
    if not (math.isfinite(cached_f) and math.isfinite(expected_f)):
        return False
    return math.isclose(cached_f, expected_f, rel_tol=0.0, abs_tol=1e-6)


def validate_cache_provenance(silver_object_key: str, etl_version: int) -> None:
    """Reject missing or ill-typed Silver provenance before serializing a stage cache."""
    if not isinstance(silver_object_key, str) or not silver_object_key.strip():
        raise ValueError("silver_object_key must be a non-empty string")
    if not isinstance(etl_version, int) or isinstance(etl_version, bool):
        raise ValueError("etl_version must be an integer")


def cache_provenance_matches(
    cached_silver_object_key: Any,
    cached_etl_version: Any,
    *,
    silver_object_key: str,
    etl_version: int,
) -> bool:
    """Return whether cached Silver provenance strictly matches the expected stage row."""
    if not isinstance(silver_object_key, str) or not silver_object_key.strip():
        return False
    if not isinstance(etl_version, int) or isinstance(etl_version, bool):
        return False
    if not isinstance(cached_silver_object_key, str) or not cached_silver_object_key.strip():
        return False
    if not isinstance(cached_etl_version, int) or isinstance(cached_etl_version, bool):
        return False
    return cached_silver_object_key == silver_object_key and cached_etl_version == etl_version
