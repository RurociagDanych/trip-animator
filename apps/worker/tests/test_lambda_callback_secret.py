from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.stub import Stubber
from trip_worker import lambda_handler
from trip_worker.lambda_secret import (
    PARAMETER_ENV,
    PLAIN_ENV,
    default_client,
    reset_callback_secret_cache,
    resolve_callback_secret,
)

PARAM = "/trip-animator/render-callback-secret"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(PLAIN_ENV, raising=False)
    monkeypatch.delenv(PARAMETER_ENV, raising=False)
    reset_callback_secret_cache()
    yield
    reset_callback_secret_cache()


def _ssm() -> Any:
    return boto3.client(
        "ssm",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )


def _ok(value: str) -> dict[str, Any]:
    return {"Parameter": {"Name": PARAM, "Type": "SecureString", "Value": value}}


def test_plain_env_wins_and_never_touches_ssm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PLAIN_ENV, " local-secret ")
    monkeypatch.setenv(PARAMETER_ENV, PARAM)

    def boom() -> Any:
        raise AssertionError("ssm must not be used")

    assert resolve_callback_secret(client_factory=boom) == "local-secret"


def test_no_configuration_returns_empty() -> None:
    assert resolve_callback_secret() == ""


def test_parameter_read_with_decryption_and_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PARAMETER_ENV, PARAM)
    client = _ssm()
    with Stubber(client) as stub:
        stub.add_response(
            "get_parameter",
            _ok("s3cret\n"),
            {"Name": PARAM, "WithDecryption": True},
        )
        assert resolve_callback_secret(client_factory=lambda: client) == "s3cret"
        assert resolve_callback_secret(client_factory=lambda: client) == "s3cret"
        stub.assert_no_pending_responses()


def test_read_failure_returns_empty_logs_error_and_is_not_cached(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(PARAMETER_ENV, PARAM)
    client = _ssm()
    with Stubber(client) as stub:
        stub.add_client_error("get_parameter", service_error_code="AccessDeniedException")
        stub.add_response("get_parameter", _ok("recovered"))
        with caplog.at_level("ERROR"):
            assert resolve_callback_secret(client_factory=lambda: client) == ""
        assert any("callback secret" in r.getMessage().lower() for r in caplog.records)
        assert "recovered" not in caplog.text
        assert resolve_callback_secret(client_factory=lambda: client) == "recovered"
        stub.assert_no_pending_responses()


def test_client_construction_failure_is_handled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PARAMETER_ENV, PARAM)

    def broken() -> Any:
        raise ClientError({"Error": {"Code": "x", "Message": "y"}}, "GetParameter")

    assert resolve_callback_secret(client_factory=broken) == ""


def test_empty_parameter_value_is_treated_as_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PARAMETER_ENV, PARAM)
    client = _ssm()
    with Stubber(client) as stub:
        stub.add_response("get_parameter", _ok("  "))
        assert resolve_callback_secret(client_factory=lambda: client) == ""


def test_callback_signed_with_secret_from_ssm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PARAMETER_ENV, PARAM)
    client = _ssm()
    sent: list[dict[str, str]] = []
    monkeypatch.setattr(lambda_handler, "default_client", lambda: client)
    with Stubber(client) as stub:
        stub.add_response("get_parameter", _ok("from-ssm"))
        lambda_handler._send_callback_best_effort(
            callback_url="https://api.example.test/cb",
            callback_secret=None,
            payload={"job_id": "j", "event": "failed"},
            post_fn=lambda _u, headers, _b: sent.append(headers),
        )
    assert len(sent) == 1
    assert sent[0]["X-Trip-Signature"]


def test_callback_skipped_when_ssm_read_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PARAMETER_ENV, PARAM)
    client = _ssm()
    sent: list[dict[str, str]] = []
    monkeypatch.setattr(lambda_handler, "default_client", lambda: client)
    with Stubber(client) as stub:
        stub.add_client_error("get_parameter", service_error_code="ThrottlingException")
        lambda_handler._send_callback_best_effort(
            callback_url="https://api.example.test/cb",
            callback_secret=None,
            payload={"job_id": "j", "event": "failed"},
            post_fn=lambda _u, headers, _b: sent.append(headers),
        )
    assert sent == []


def test_default_client_uses_short_timeouts_and_limited_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_client(service: str, **kwargs: Any) -> object:
        captured["service"] = service
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(boto3, "client", fake_client)
    default_client()
    config = captured["config"]
    assert captured["service"] == "ssm"
    assert config.connect_timeout == 2
    assert config.read_timeout == 3
    assert config.retries == {"max_attempts": 2}
