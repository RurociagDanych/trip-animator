from __future__ import annotations

import asyncio
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import trip_api.strava_oauth as strava_oauth
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

if TYPE_CHECKING:
    from conftest import AppHarness, HarnessFactory
from trip_api.db import OAuthConnection
from trip_api.security import SsrfBlockedError, decrypt_secret, encrypt_secret
from trip_api.strava_oauth import (
    StravaCredentialsUnsetError,
    StravaNotConnectedError,
    StravaOAuthError,
    StravaRefreshError,
    StravaTransientError,
    aensure_valid_strava_access_token,
    ensure_valid_strava_access_token,
    oauth_aad,
)


def _fake_public_getaddrinfo(
    host: str,
    port: object,
    family: int = 0,
    type: int = 0,  # noqa: A002
    proto: int = 0,
    flags: int = 0,
) -> list[Any]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


def _seed_connection(
    harness: AppHarness,
    user_id: uuid.UUID,
    *,
    access_token: str = "initial-access",  # noqa: S107
    refresh_token: str = "initial-refresh",  # noqa: S107
    expires_at: datetime,
) -> uuid.UUID:
    key = harness.settings.decoded_encryption_key
    aad = oauth_aad(user_id)
    with harness.session_factory() as db:
        conn = OAuthConnection(
            user_id=user_id,
            provider="strava",
            external_athlete_id="9001",
            access_token_enc=encrypt_secret(access_token, key, aad=aad),
            refresh_token_enc=encrypt_secret(refresh_token, key, aad=aad),
            expires_at=expires_at,
            scope="read,activity:read_all",
        )
        db.add(conn)
        db.commit()
        return conn.id


def test_sync_and_async_fast_path_skips_http(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("fast-path@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    conn_id = _seed_connection(
        harness,
        user.id,
        access_token="valid-access",
        expires_at=now + timedelta(minutes=10),
    )

    called = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        called["n"] += 1
        return httpx.Response(500)

    transport = httpx.MockTransport(handler)
    sync_factory = lambda: httpx.Client(transport=transport, follow_redirects=False)  # noqa: E731
    async_factory = lambda: httpx.AsyncClient(transport=transport, follow_redirects=False)  # noqa: E731

    with harness.session_factory() as db:
        token_sync = ensure_valid_strava_access_token(
            db=db,
            settings=harness.settings,
            client_factory=sync_factory,
            user_id=user.id,
            now=now,
        )
        conn = db.get(OAuthConnection, conn_id)
        assert conn is not None
        token_async = asyncio.run(
            aensure_valid_strava_access_token(
                db=db,
                settings=harness.settings,
                client_factory=async_factory,
                conn=conn,
                now=now,
            )
        )

    assert token_sync == "valid-access"
    assert token_async == "valid-access"
    assert called["n"] == 0


def test_sync_and_async_refresh_updates_db_and_caller_conn_cleanly(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("refresh-basic@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    conn_id = _seed_connection(
        harness,
        user.id,
        access_token="expired-1",
        refresh_token="refresh-1",
        expires_at=now - timedelta(minutes=1),
    )

    responses = [
        {
            "access_token": "fresh-sync",
            "refresh_token": "refresh-2",
            "expires_at": int((now + timedelta(hours=2)).timestamp()),
        },
        {
            "access_token": "fresh-async",
            "refresh_token": "refresh-3",
            "expires_at": int((now + timedelta(hours=4)).timestamp()),
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/oauth/token"
        return httpx.Response(200, json=responses.pop(0))

    transport = httpx.MockTransport(handler)
    sync_factory = lambda: httpx.Client(transport=transport, follow_redirects=False)  # noqa: E731
    async_factory = lambda: httpx.AsyncClient(transport=transport, follow_redirects=False)  # noqa: E731

    with harness.session_factory() as db:
        conn = db.get(OAuthConnection, conn_id)
        assert conn is not None
        token_sync = ensure_valid_strava_access_token(
            db=db,
            settings=harness.settings,
            client_factory=sync_factory,
            conn=conn,
            now=now,
        )
        assert token_sync == "fresh-sync"
        assert conn not in db.dirty
        assert (
            decrypt_secret(
                conn.access_token_enc,
                harness.settings.decoded_encryption_key,
                aad=oauth_aad(user.id),
            )
            == "fresh-sync"
        )

    with harness.session_factory() as db:
        token_async = asyncio.run(
            aensure_valid_strava_access_token(
                db=db,
                settings=harness.settings,
                client_factory=async_factory,
                user_id=user.id,
                now=now + timedelta(hours=3),
            )
        )
        assert token_async == "fresh-async"

    with harness.session_factory() as db:
        persisted = db.get(OAuthConnection, conn_id)
        assert persisted is not None
        assert (
            decrypt_secret(
                persisted.access_token_enc,
                harness.settings.decoded_encryption_key,
                aad=oauth_aad(user.id),
            )
            == "fresh-async"
        )
        assert (
            decrypt_secret(
                persisted.refresh_token_enc,
                harness.settings.decoded_encryption_key,
                aad=oauth_aad(user.id),
            )
            == "refresh-3"
        )


def test_missing_connection_and_unset_credentials(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness(strava_client_id="", strava_client_secret="")
    user = harness.create_user("missing-creds@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    transport = httpx.MockTransport(lambda _req: httpx.Response(500))
    sync_factory = lambda: httpx.Client(transport=transport, follow_redirects=False)  # noqa: E731
    async_factory = lambda: httpx.AsyncClient(transport=transport, follow_redirects=False)  # noqa: E731

    with harness.session_factory() as db:
        with pytest.raises(StravaNotConnectedError):
            ensure_valid_strava_access_token(
                db=db,
                settings=harness.settings,
                client_factory=sync_factory,
                user_id=user.id,
                now=now,
            )
        with pytest.raises(StravaNotConnectedError):
            asyncio.run(
                aensure_valid_strava_access_token(
                    db=db,
                    settings=harness.settings,
                    client_factory=async_factory,
                    user_id=user.id,
                    now=now,
                )
            )

    _seed_connection(
        harness,
        user.id,
        expires_at=now - timedelta(minutes=5),
    )
    with harness.session_factory() as db:
        with pytest.raises(StravaCredentialsUnsetError):
            ensure_valid_strava_access_token(
                db=db,
                settings=harness.settings,
                client_factory=sync_factory,
                user_id=user.id,
                now=now,
            )
        with pytest.raises(StravaCredentialsUnsetError):
            asyncio.run(
                aensure_valid_strava_access_token(
                    db=db,
                    settings=harness.settings,
                    client_factory=async_factory,
                    user_id=user.id,
                    now=now,
                )
            )


def test_cas_conflict_returns_winner_token_without_overwriting(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("cas-winner@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    conn_id = _seed_connection(
        harness,
        user.id,
        access_token="expired-access",
        refresh_token="old-refresh",
        expires_at=now - timedelta(minutes=5),
    )

    key = harness.settings.decoded_encryption_key
    aad = oauth_aad(user.id)

    def handler(_request: httpx.Request) -> httpx.Response:
        with harness.session_factory() as other_db:
            row = other_db.get(OAuthConnection, conn_id)
            assert row is not None
            row.access_token_enc = encrypt_secret("winner-access", key, aad=aad)
            row.refresh_token_enc = encrypt_secret("winner-refresh", key, aad=aad)
            row.expires_at = now + timedelta(hours=6)
            other_db.commit()
        return httpx.Response(
            200,
            json={
                "access_token": "loser-access",
                "refresh_token": "loser-refresh",
                "expires_at": int((now + timedelta(hours=6)).timestamp()),
            },
        )

    transport = httpx.MockTransport(handler)
    sync_factory = lambda: httpx.Client(transport=transport, follow_redirects=False)  # noqa: E731

    with harness.session_factory() as db:
        token = ensure_valid_strava_access_token(
            db=db,
            settings=harness.settings,
            client_factory=sync_factory,
            user_id=user.id,
            now=now,
        )

    assert token == "winner-access"
    with harness.session_factory() as db:
        row = db.get(OAuthConnection, conn_id)
        assert row is not None
        assert decrypt_secret(row.access_token_enc, key, aad=aad) == "winner-access"
        assert decrypt_secret(row.refresh_token_enc, key, aad=aad) == "winner-refresh"


def test_cas_conflict_with_still_expired_row_retries_once_then_fails(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("cas-retry@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    conn_id = _seed_connection(
        harness,
        user.id,
        access_token="expired-0",
        refresh_token="refresh-0",
        expires_at=now - timedelta(minutes=5),
    )

    key = harness.settings.decoded_encryption_key
    aad = oauth_aad(user.id)
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        with harness.session_factory() as other_db:
            row = other_db.get(OAuthConnection, conn_id)
            assert row is not None
            row.access_token_enc = encrypt_secret(f"expired-{calls['n']}", key, aad=aad)
            row.refresh_token_enc = encrypt_secret(f"refresh-{calls['n']}", key, aad=aad)
            row.expires_at = now - timedelta(minutes=2)
            other_db.commit()
        return httpx.Response(
            200,
            json={
                "access_token": f"attempt-{calls['n']}",
                "refresh_token": f"attempt-refresh-{calls['n']}",
                "expires_at": int((now + timedelta(hours=6)).timestamp()),
            },
        )

    transport = httpx.MockTransport(handler)
    sync_factory = lambda: httpx.Client(transport=transport, follow_redirects=False)  # noqa: E731

    with harness.session_factory() as db:
        with pytest.raises(StravaRefreshError):
            ensure_valid_strava_access_token(
                db=db,
                settings=harness.settings,
                client_factory=sync_factory,
                user_id=user.id,
                now=now,
            )

    assert calls["n"] == 2


def test_4xx_recovers_when_other_process_rotated_token(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("rotated-4xx@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    conn_id = _seed_connection(
        harness,
        user.id,
        access_token="expired-access",
        refresh_token="stale-refresh",
        expires_at=now - timedelta(minutes=5),
    )

    key = harness.settings.decoded_encryption_key
    aad = oauth_aad(user.id)

    def handler(_request: httpx.Request) -> httpx.Response:
        with harness.session_factory() as other_db:
            row = other_db.get(OAuthConnection, conn_id)
            assert row is not None
            row.access_token_enc = encrypt_secret("rotated-winner-access", key, aad=aad)
            row.refresh_token_enc = encrypt_secret("rotated-winner-refresh", key, aad=aad)
            row.expires_at = now + timedelta(hours=6)
            other_db.commit()
        return httpx.Response(400, json={"message": "invalid_grant"})

    transport = httpx.MockTransport(handler)
    async_factory = lambda: httpx.AsyncClient(transport=transport, follow_redirects=False)  # noqa: E731

    with harness.session_factory() as db:
        token = asyncio.run(
            aensure_valid_strava_access_token(
                db=db,
                settings=harness.settings,
                client_factory=async_factory,
                user_id=user.id,
                now=now,
            )
        )

    assert token == "rotated-winner-access"


def test_disconnect_mid_refresh_raises_not_connected(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("disconnect-mid@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    conn_id = _seed_connection(
        harness,
        user.id,
        expires_at=now - timedelta(minutes=5),
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        with harness.session_factory() as other_db:
            row = other_db.get(OAuthConnection, conn_id)
            assert row is not None
            other_db.delete(row)
            other_db.commit()
        return httpx.Response(
            200,
            json={
                "access_token": "orphaned-access",
                "refresh_token": "orphaned-refresh",
                "expires_at": int((now + timedelta(hours=6)).timestamp()),
            },
        )

    transport = httpx.MockTransport(handler)
    sync_factory = lambda: httpx.Client(transport=transport, follow_redirects=False)  # noqa: E731

    with harness.session_factory() as db:
        with pytest.raises(StravaNotConnectedError):
            ensure_valid_strava_access_token(
                db=db,
                settings=harness.settings,
                client_factory=sync_factory,
                user_id=user.id,
                now=now,
            )


def test_transient_permanent_and_ssrf_error_classification(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("errors@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    _seed_connection(
        harness,
        user.id,
        expires_at=now - timedelta(minutes=5),
    )

    def _raise_connect_error(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    transient_handlers = [
        _raise_connect_error,
        lambda _req: httpx.Response(408, json={"message": "timeout"}),
        lambda _req: httpx.Response(429, json={"message": "rate limited"}),
        lambda _req: httpx.Response(503, json={"message": "unavailable"}),
    ]
    for h in transient_handlers:
        transport = httpx.MockTransport(h)
        factory = lambda t=transport: httpx.Client(transport=t, follow_redirects=False)  # noqa: E731
        with harness.session_factory() as db:
            with pytest.raises(StravaTransientError):
                ensure_valid_strava_access_token(
                    db=db,
                    settings=harness.settings,
                    client_factory=factory,
                    user_id=user.id,
                    now=now,
                )

    permanent_cases: list[tuple[Any, int]] = [
        (lambda _req: httpx.Response(302, headers={"Location": "https://evil.example"}), 302),
        (lambda _req: httpx.Response(401, json={"message": "unauthorized"}), 401),
        (lambda _req: httpx.Response(200, content=b"not-json"), 200),
        (lambda _req: httpx.Response(200, json={"expires_at": 123456}), 200),
    ]
    for h, expected_status in permanent_cases:
        transport = httpx.MockTransport(h)
        factory = lambda t=transport: httpx.Client(transport=t, follow_redirects=False)  # noqa: E731
        with harness.session_factory() as db:
            with pytest.raises(StravaRefreshError) as exc_info:
                ensure_valid_strava_access_token(
                    db=db,
                    settings=harness.settings,
                    client_factory=factory,
                    user_id=user.id,
                    now=now,
                )
            assert exc_info.value.status_code == expected_status

    ssrf_harness = make_harness(strava_api_base_url="http://127.0.0.1:9999")
    ssrf_user = ssrf_harness.create_user("ssrf@example.com")
    _seed_connection(ssrf_harness, ssrf_user.id, expires_at=now - timedelta(minutes=5))
    ssrf_transport = httpx.MockTransport(lambda _r: httpx.Response(200))
    dummy_factory = lambda: httpx.Client(transport=ssrf_transport)  # noqa: E731
    with ssrf_harness.session_factory() as db:
        with pytest.raises(SsrfBlockedError) as ssrf_exc:
            ensure_valid_strava_access_token(
                db=db,
                settings=ssrf_harness.settings,
                client_factory=dummy_factory,
                user_id=ssrf_user.id,
                now=now,
            )
        assert not isinstance(ssrf_exc.value, StravaOAuthError)


def test_singleflight_coalesces_concurrent_threads_and_async_tasks(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("singleflight@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    _seed_connection(
        harness,
        user.id,
        expires_at=now - timedelta(minutes=5),
    )

    entered = threading.Event()
    release = threading.Event()
    count_lock = threading.Lock()
    http_calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        with count_lock:
            http_calls["n"] += 1
        entered.set()
        assert release.wait(timeout=5.0)
        return httpx.Response(
            200,
            json={
                "access_token": "coalesced-token",
                "refresh_token": "coalesced-refresh",
                "expires_at": int((now + timedelta(hours=6)).timestamp()),
            },
        )

    transport = httpx.MockTransport(handler)
    sync_factory = lambda: httpx.Client(transport=transport, follow_redirects=False)  # noqa: E731

    workers = 6
    barrier = threading.Barrier(workers)

    def _run_worker(_idx: int) -> str:
        with harness.session_factory() as db:
            barrier.wait(timeout=5.0)
            return ensure_valid_strava_access_token(
                db=db,
                settings=harness.settings,
                client_factory=sync_factory,
                user_id=user.id,
                now=now,
            )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_worker, i) for i in range(workers)]
        assert entered.wait(timeout=5.0)
        release.set()
        results = [f.result(timeout=10.0) for f in futures]

    assert results == ["coalesced-token"] * workers
    assert http_calls["n"] == 1

    async_user = harness.create_user("singleflight-async@example.com")
    _seed_connection(harness, async_user.id, expires_at=now - timedelta(minutes=5))
    async_calls = {"n": 0}

    async def _run_async_gather() -> list[str]:
        async_entered = asyncio.Event()
        async_release = asyncio.Event()

        async def async_handler(_request: httpx.Request) -> httpx.Response:
            with count_lock:
                async_calls["n"] += 1
            async_entered.set()
            await asyncio.wait_for(async_release.wait(), timeout=5.0)
            return httpx.Response(
                200,
                json={
                    "access_token": "coalesced-async-token",
                    "refresh_token": "coalesced-async-refresh",
                    "expires_at": int((now + timedelta(hours=6)).timestamp()),
                },
            )

        async_transport = httpx.MockTransport(async_handler)
        async_factory = lambda: httpx.AsyncClient(  # noqa: E731
            transport=async_transport, follow_redirects=False
        )

        async def _one() -> str:
            with harness.session_factory() as db:
                return await aensure_valid_strava_access_token(
                    db=db,
                    settings=harness.settings,
                    client_factory=async_factory,
                    user_id=async_user.id,
                    now=now,
                )

        tasks = [asyncio.create_task(_one()) for _ in range(5)]
        await asyncio.wait_for(async_entered.wait(), timeout=5.0)
        await asyncio.sleep(0.05)
        async_release.set()
        return list(await asyncio.gather(*tasks))

    async_results = asyncio.run(_run_async_gather())
    assert async_results == ["coalesced-async-token"] * 5
    assert async_calls["n"] == 1


def test_zero_open_db_transactions_during_http_refresh(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("zero-tx@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    _seed_connection(
        harness,
        user.id,
        expires_at=now - timedelta(minutes=5),
    )

    active_checkouts = {"n": 0}

    @event.listens_for(harness.engine, "checkout")
    def _on_checkout(_dbapi_conn: Any, _conn_record: Any, _conn_proxy: Any) -> None:
        active_checkouts["n"] += 1

    @event.listens_for(harness.engine, "checkin")
    def _on_checkin(_dbapi_conn: Any, _conn_record: Any) -> None:
        active_checkouts["n"] -= 1

    observed: dict[str, Any] = {}

    with harness.session_factory() as db:

        def handler(_request: httpx.Request) -> httpx.Response:
            observed["caller_in_tx"] = db.in_transaction()
            observed["active_checkouts"] = active_checkouts["n"]
            return httpx.Response(
                200,
                json={
                    "access_token": "no-tx-token",
                    "refresh_token": "no-tx-refresh",
                    "expires_at": int((now + timedelta(hours=6)).timestamp()),
                },
            )

        transport = httpx.MockTransport(handler)
        sync_factory = lambda: httpx.Client(transport=transport, follow_redirects=False)  # noqa: E731
        token = ensure_valid_strava_access_token(
            db=db,
            settings=harness.settings,
            client_factory=sync_factory,
            user_id=user.id,
            now=now,
        )

    assert token == "no-tx-token"
    assert observed == {"caller_in_tx": False, "active_checkouts": 0}


def test_singleflight_leader_cancellation_raises_transient_error_to_waiter(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("cancel-leader@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    _seed_connection(
        harness,
        user.id,
        expires_at=now - timedelta(minutes=5),
    )

    async def _run() -> None:
        leader_entered = asyncio.Event()
        never_finish = asyncio.Event()

        async def _hanging_handler(_request: httpx.Request) -> httpx.Response:
            leader_entered.set()
            await never_finish.wait()
            return httpx.Response(200)

        transport = httpx.MockTransport(_hanging_handler)
        async_factory = lambda: httpx.AsyncClient(  # noqa: E731
            transport=transport, follow_redirects=False
        )

        async def _call() -> str:
            with harness.session_factory() as db:
                return await aensure_valid_strava_access_token(
                    db=db,
                    settings=harness.settings,
                    client_factory=async_factory,
                    user_id=user.id,
                    now=now,
                )

        leader_task = asyncio.create_task(_call())
        await asyncio.wait_for(leader_entered.wait(), timeout=5.0)
        waiter_task = asyncio.create_task(_call())
        await asyncio.sleep(0.05)

        leader_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leader_task

        with pytest.raises(StravaTransientError, match="interrupted"):
            await waiter_task

    asyncio.run(_run())


def test_async_waiters_do_not_starve_leader_on_tiny_default_executor(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    monkeypatch.setattr(strava_oauth, "_SINGLEFLIGHT_WAIT_SECONDS", 4.0)
    harness = make_harness()
    user = harness.create_user("tiny-executor@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    _seed_connection(harness, user.id, expires_at=now - timedelta(minutes=5))

    async def _run() -> float:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=2))
        leader_entered = asyncio.Event()

        async def _slow_handler(_request: httpx.Request) -> httpx.Response:
            leader_entered.set()
            await asyncio.sleep(0.4)
            return httpx.Response(
                200,
                json={
                    "access_token": "tiny-access",
                    "refresh_token": "tiny-refresh",
                    "expires_at": int((now + timedelta(hours=6)).timestamp()),
                },
            )

        transport = httpx.MockTransport(_slow_handler)
        async_factory = lambda: httpx.AsyncClient(  # noqa: E731
            transport=transport, follow_redirects=False
        )

        async def _call() -> str:
            with harness.session_factory() as db:
                return await aensure_valid_strava_access_token(
                    db=db,
                    settings=harness.settings,
                    client_factory=async_factory,
                    user_id=user.id,
                    now=now,
                )

        started = time.monotonic()
        leader = asyncio.create_task(_call())
        await asyncio.wait_for(leader_entered.wait(), timeout=5.0)
        waiters = [asyncio.create_task(_call()) for _ in range(2)]
        tokens = await asyncio.gather(leader, *waiters)
        assert tokens == ["tiny-access"] * 3
        return time.monotonic() - started

    assert asyncio.run(_run()) < 2.0


@pytest.mark.parametrize("use_async", [False, True])
def test_4xx_polls_for_rotation_committed_late_by_other_process(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
    use_async: bool,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user(f"late-commit-{use_async}@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    conn_id = _seed_connection(
        harness,
        user.id,
        refresh_token="stale-refresh",  # noqa: S106
        expires_at=now - timedelta(minutes=5),
    )
    key = harness.settings.decoded_encryption_key
    aad = oauth_aad(user.id)

    def _commit_rotation_late() -> None:
        time.sleep(0.35)
        with harness.session_factory() as other_db:
            row = other_db.get(OAuthConnection, conn_id)
            assert row is not None
            row.access_token_enc = encrypt_secret("late-winner-access", key, aad=aad)
            row.refresh_token_enc = encrypt_secret("late-winner-refresh", key, aad=aad)
            row.expires_at = now + timedelta(hours=6)
            other_db.commit()

    def handler(_request: httpx.Request) -> httpx.Response:
        threading.Thread(target=_commit_rotation_late, daemon=True).start()
        return httpx.Response(400, json={"message": "invalid_grant"})

    transport = httpx.MockTransport(handler)
    with harness.session_factory() as db:
        if use_async:
            token = asyncio.run(
                aensure_valid_strava_access_token(
                    db=db,
                    settings=harness.settings,
                    client_factory=lambda: httpx.AsyncClient(
                        transport=transport, follow_redirects=False
                    ),
                    user_id=user.id,
                    now=now,
                )
            )
        else:
            token = ensure_valid_strava_access_token(
                db=db,
                settings=harness.settings,
                client_factory=lambda: httpx.Client(transport=transport, follow_redirects=False),
                user_id=user.id,
                now=now,
            )

    assert token == "late-winner-access"


def test_4xx_with_unchanged_row_stays_permanent_after_polling(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("revoked-poll@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    _seed_connection(harness, user.id, expires_at=now - timedelta(minutes=5))
    transport = httpx.MockTransport(lambda _r: httpx.Response(400, json={"message": "revoked"}))

    with harness.session_factory() as db:
        with pytest.raises(StravaRefreshError) as exc_info:
            ensure_valid_strava_access_token(
                db=db,
                settings=harness.settings,
                client_factory=lambda: httpx.Client(transport=transport, follow_redirects=False),
                user_id=user.id,
                now=now,
            )

    assert exc_info.value.status_code == 400


def test_unexpected_leader_error_is_classified_the_same_for_leader_and_waiters(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("unexpected-error@example.com")
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    _seed_connection(harness, user.id, expires_at=now - timedelta(minutes=5))

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise OperationalError("UPDATE oauth SET secret=:p", {"p": "s3cr3t-param"}, Exception("x"))

    monkeypatch.setattr(strava_oauth, "_commit_cas_update", _boom)

    async def _run() -> list[BaseException]:
        leader_entered = asyncio.Event()

        async def _handler(_request: httpx.Request) -> httpx.Response:
            leader_entered.set()
            await asyncio.sleep(0.3)
            return httpx.Response(
                200,
                json={
                    "access_token": "a",
                    "refresh_token": "r",
                    "expires_at": int((now + timedelta(hours=6)).timestamp()),
                },
            )

        transport = httpx.MockTransport(_handler)
        factory = lambda: httpx.AsyncClient(  # noqa: E731
            transport=transport, follow_redirects=False
        )

        async def _call() -> str:
            with harness.session_factory() as db:
                return await aensure_valid_strava_access_token(
                    db=db,
                    settings=harness.settings,
                    client_factory=factory,
                    user_id=user.id,
                    now=now,
                )

        leader = asyncio.create_task(_call())
        await asyncio.wait_for(leader_entered.wait(), timeout=5.0)
        waiter = asyncio.create_task(_call())
        results = await asyncio.gather(leader, waiter, return_exceptions=True)
        return [r for r in results if isinstance(r, BaseException)]

    errors = asyncio.run(_run())

    assert len(errors) == 2
    for err in errors:
        assert isinstance(err, StravaTransientError)
        assert "UPDATE" not in str(err)
        assert "s3cr3t-param" not in str(err)
        chain: list[BaseException] = []
        link: BaseException | None = err.__cause__
        while link is not None:
            chain.append(link)
            link = link.__cause__
        assert any(isinstance(c, OperationalError) for c in chain)


def test_singleflight_wait_covers_leader_worst_case() -> None:
    timeout = httpx.Timeout(strava_oauth._HTTP_TIMEOUT_CEILING_SECONDS)
    per_attempt = sum(
        phase or 0.0 for phase in (timeout.connect, timeout.write, timeout.read, timeout.pool)
    )
    worst_case = strava_oauth._REFRESH_ATTEMPTS * per_attempt
    assert strava_oauth._SINGLEFLIGHT_WAIT_SECONDS > worst_case


def test_refresh_updated_at_uses_wall_clock_not_caller_now(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake_public_getaddrinfo)
    harness = make_harness()
    user = harness.create_user("updated-at@example.com")
    caller_now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    conn_id = _seed_connection(harness, user.id, expires_at=caller_now - timedelta(minutes=5))
    transport = httpx.MockTransport(
        lambda _r: httpx.Response(
            200,
            json={
                "access_token": "a",
                "refresh_token": "r",
                "expires_at": int((caller_now + timedelta(hours=6)).timestamp()),
            },
        )
    )

    with harness.session_factory() as db:
        ensure_valid_strava_access_token(
            db=db,
            settings=harness.settings,
            client_factory=lambda: httpx.Client(transport=transport, follow_redirects=False),
            user_id=user.id,
            now=caller_now,
        )

    with harness.session_factory() as db:
        row = db.get(OAuthConnection, conn_id)
        assert row is not None
        updated_at = row.updated_at.replace(tzinfo=row.updated_at.tzinfo or UTC)
    assert abs((datetime.now(UTC) - updated_at).total_seconds()) < 60
