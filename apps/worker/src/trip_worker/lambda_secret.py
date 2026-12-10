"""Resolve the render callback HMAC secret from the environment or SSM."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

PLAIN_ENV = "RENDER_CALLBACK_SECRET"
PARAMETER_ENV = "RENDER_CALLBACK_SECRET_PARAMETER"

_lock = threading.Lock()
_cached: dict[str, str] = {}


def default_client() -> Any:
    """Build the SSM client with short timeouts so a stall cannot eat the invocation."""
    import boto3
    from botocore.config import Config

    config = Config(connect_timeout=2, read_timeout=3, retries={"max_attempts": 2})
    return boto3.client("ssm", config=config)


def reset_callback_secret_cache() -> None:
    """Forget the cached secret (tests only)."""
    with _lock:
        _cached.clear()


def resolve_callback_secret(*, client_factory: Callable[[], Any] = default_client) -> str:
    """Return the callback secret, or an empty string when unavailable.

    A plain env value wins. Otherwise the SSM parameter is read once and cached; failures
    are logged and not cached so a later invocation can retry.
    """
    plain = os.environ.get(PLAIN_ENV, "").strip()
    if plain:
        return plain
    parameter = os.environ.get(PARAMETER_ENV, "").strip()
    if not parameter:
        return ""
    with _lock:
        cached = _cached.get(parameter)
        if cached:
            return cached
        try:
            response = client_factory().get_parameter(Name=parameter, WithDecryption=True)
            value = str(response["Parameter"]["Value"]).strip()
        except Exception as exc:
            logger.error("Could not read render callback secret parameter: %s", exc)
            return ""
        if not value:
            logger.error("Render callback secret parameter is empty")
            return ""
        _cached[parameter] = value
        return value
