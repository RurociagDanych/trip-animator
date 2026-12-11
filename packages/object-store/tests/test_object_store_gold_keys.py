from __future__ import annotations

import uuid

import pytest
from trip_object_store import (
    LEGACY_SHARED_GOLD_KEY,
    gold_user_candidate_key,
    gold_user_key,
    gold_user_prefix,
)

USER_A = uuid.UUID("11111111-1111-4111-8111-111111111111")
USER_B = uuid.UUID("22222222-2222-4222-8222-222222222222")


def test_gold_user_keys_are_built_from_the_full_uuid() -> None:
    assert gold_user_prefix(USER_A) == f"gold/users/{USER_A}/"
    assert gold_user_key(USER_A) == f"gold/users/{USER_A}/trip_analytics.duckdb"
    build_id = uuid.UUID("33333333-3333-4333-8333-333333333333")
    assert gold_user_candidate_key(USER_A, build_id) == (
        f"gold/users/{USER_A}/candidates/{build_id.hex}.duckdb"
    )


def test_gold_user_prefix_ends_with_a_slash_and_never_matches_another_user() -> None:
    prefix = gold_user_prefix(USER_A)
    assert prefix.endswith("/")
    assert not gold_user_key(USER_B).startswith(prefix)


def test_gold_user_candidate_lives_under_the_user_prefix() -> None:
    assert gold_user_candidate_key(USER_A, uuid.uuid4()).startswith(gold_user_prefix(USER_A))


@pytest.mark.parametrize("value", ["../x", str(USER_A), "", "a/b"])
def test_gold_key_helpers_reject_non_uuid_input(value: str) -> None:
    with pytest.raises(TypeError):
        gold_user_prefix(value)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        gold_user_key(value)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        gold_user_candidate_key(USER_A, value)  # type: ignore[arg-type]


def test_legacy_shared_key_is_distinct_from_every_user_key() -> None:
    assert LEGACY_SHARED_GOLD_KEY == "gold/trip_analytics.duckdb"
    assert not gold_user_key(USER_A).startswith(LEGACY_SHARED_GOLD_KEY)
