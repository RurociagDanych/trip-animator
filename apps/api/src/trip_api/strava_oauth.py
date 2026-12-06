"""Strava OAuth token access with in-process singleflight refresh and CAS persistence."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
from sqlalchemy import Connection, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from trip_api.config import Settings
from trip_api.db import OAuthConnection, get_isolated_engine
from trip_api.deps import ensure_utc
from trip_api.security import (
    SsrfBlockedError,
    decrypt_secret,
    encrypt_secret,
    validate_outbound_url,
)

logger = logging.getLogger(__name__)

TOKEN_REFRESH_LEEWAY = timedelta(seconds=60)
# Largest httpx timeout among the refresh clients (vault_sync uses 20 s). A scalar httpx
# timeout applies separately to the connect, write, read and pool phases, so one leader
# attempt can take up to four times that, plus DNS resolution and the DB writes.
_HTTP_TIMEOUT_CEILING_SECONDS = 20.0
_HTTPX_TIMEOUT_PHASES = 4
_REFRESH_ATTEMPTS = 2
_DNS_ALLOWANCE_SECONDS = 10.0
_DB_ALLOWANCE_SECONDS = 10.0
_SINGLEFLIGHT_WAIT_SECONDS = (
    _REFRESH_ATTEMPTS
    * (_HTTPX_TIMEOUT_PHASES * _HTTP_TIMEOUT_CEILING_SECONDS + _DNS_ALLOWANCE_SECONDS)
    + _DB_ALLOWANCE_SECONDS
)
# Another process may have won the refresh at Strava but not committed yet; Strava then
# rejects our stale refresh token with 4xx. Bounded so a revoked token still fails fast.
_ROTATION_POLL_ATTEMPTS = 3
_ROTATION_POLL_INTERVAL_SECONDS = 0.3


class StravaOAuthError(RuntimeError):
    """Base error for Strava OAuth token handling."""


class StravaNotConnectedError(StravaOAuthError):
    """Raised when the user has no Strava connection (or it vanished mid-refresh)."""


class StravaCredentialsUnsetError(StravaOAuthError):
    """Raised when a refresh is needed but the Strava client credentials are not configured."""


class StravaTransientError(StravaOAuthError):
    """A retryable failure: upstream 408/429/5xx, transport errors, or an unexpected local error."""


class StravaRefreshError(StravaOAuthError):
    """A permanent refresh failure, carrying the upstream HTTP status when there is one."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class _ConnectionSnapshot:
    conn_id: uuid.UUID
    user_id: uuid.UUID
    access_token_enc: str
    refresh_token_enc: str
    expires_at: datetime


def _resolve_future(fut: asyncio.Future[None]) -> None:
    if not fut.done():
        fut.set_result(None)


@dataclass
class _RefreshFlight:
    done: threading.Event
    access_token: str | None = None
    snapshot: _ConnectionSnapshot | None = None
    error: Exception | None = None
    _waiters_lock: threading.Lock = field(default_factory=threading.Lock)
    _async_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = field(
        default_factory=list
    )

    def add_async_waiter(self) -> asyncio.Future[None]:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        with self._waiters_lock:
            if self.done.is_set():
                fut.set_result(None)
            else:
                self._async_waiters.append((loop, fut))
        return fut

    def complete(self) -> None:
        with self._waiters_lock:
            self.done.set()
            waiters = self._async_waiters
            self._async_waiters = []
        for loop, fut in waiters:
            try:
                loop.call_soon_threadsafe(_resolve_future, fut)
            except RuntimeError:
                continue


_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: dict[uuid.UUID, _RefreshFlight] = {}


def oauth_aad(user_id: uuid.UUID) -> bytes:
    """Return the AEAD associated data that binds Strava tokens to their owning user."""
    return f"oauth:{user_id}:strava".encode()


def _open_isolated_session(db: Session) -> Session:
    bind = db.get_bind()
    engine = bind.engine if isinstance(bind, Connection) else bind
    return Session(
        bind=get_isolated_engine(engine), autoflush=False, autocommit=False, expire_on_commit=False
    )


def _load_snapshot(
    db: Session,
    *,
    conn_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
) -> _ConnectionSnapshot | None:
    with _open_isolated_session(db) as iso_db:
        if conn_id is not None:
            row = iso_db.get(OAuthConnection, conn_id)
        else:
            row = iso_db.scalar(
                select(OAuthConnection).where(
                    OAuthConnection.user_id == user_id,
                    OAuthConnection.provider == "strava",
                )
            )
        if row is None:
            return None
        return _ConnectionSnapshot(
            conn_id=row.id,
            user_id=row.user_id,
            access_token_enc=row.access_token_enc,
            refresh_token_enc=row.refresh_token_enc,
            expires_at=ensure_utc(row.expires_at),
        )


def _peek_snapshot(
    db: Session,
    *,
    conn_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
) -> _ConnectionSnapshot | None:
    began_tx = not db.in_transaction()
    try:
        stmt = select(
            OAuthConnection.id,
            OAuthConnection.user_id,
            OAuthConnection.access_token_enc,
            OAuthConnection.refresh_token_enc,
            OAuthConnection.expires_at,
        )
        if conn_id is not None:
            stmt = stmt.where(OAuthConnection.id == conn_id)
        else:
            stmt = stmt.where(
                OAuthConnection.user_id == user_id, OAuthConnection.provider == "strava"
            )
        row = db.execute(stmt).first()
    finally:
        if began_tx and db.in_transaction():
            db.commit()
    if row is None:
        return None
    return _ConnectionSnapshot(
        conn_id=row.id,
        user_id=row.user_id,
        access_token_enc=row.access_token_enc,
        refresh_token_enc=row.refresh_token_enc,
        expires_at=ensure_utc(row.expires_at),
    )


def _commit_cas_update(
    db: Session,
    *,
    snap: _ConnectionSnapshot,
    new_access_enc: str,
    new_refresh_enc: str,
    new_expires_at: datetime,
) -> tuple[bool, _ConnectionSnapshot | None]:
    with _open_isolated_session(db) as iso_db:
        res = cast(
            CursorResult[Any],
            iso_db.execute(
                update(OAuthConnection)
                .where(
                    OAuthConnection.id == snap.conn_id,
                    OAuthConnection.access_token_enc == snap.access_token_enc,
                    OAuthConnection.refresh_token_enc == snap.refresh_token_enc,
                )
                .values(
                    access_token_enc=new_access_enc,
                    refresh_token_enc=new_refresh_enc,
                    expires_at=new_expires_at,
                    updated_at=datetime.now(UTC),
                )
            ),
        )
        if (res.rowcount or 0) == 1:
            iso_db.commit()
            return True, _ConnectionSnapshot(
                conn_id=snap.conn_id,
                user_id=snap.user_id,
                access_token_enc=new_access_enc,
                refresh_token_enc=new_refresh_enc,
                expires_at=new_expires_at,
            )
        iso_db.rollback()
        fresh_row = iso_db.get(OAuthConnection, snap.conn_id)
        if fresh_row is None:
            return False, None
        return False, _ConnectionSnapshot(
            conn_id=fresh_row.id,
            user_id=fresh_row.user_id,
            access_token_enc=fresh_row.access_token_enc,
            refresh_token_enc=fresh_row.refresh_token_enc,
            expires_at=ensure_utc(fresh_row.expires_at),
        )


def _sync_caller_conn(conn: OAuthConnection | None, snap: _ConnectionSnapshot | None) -> None:
    if conn is None or snap is None:
        return
    set_committed_value(conn, "access_token_enc", snap.access_token_enc)
    set_committed_value(conn, "refresh_token_enc", snap.refresh_token_enc)
    set_committed_value(conn, "expires_at", snap.expires_at)


def _acquire_flight(conn_id: uuid.UUID) -> tuple[_RefreshFlight, bool]:
    with _INFLIGHT_LOCK:
        existing = _INFLIGHT.get(conn_id)
        if existing is not None:
            return existing, False
        flight = _RefreshFlight(done=threading.Event())
        _INFLIGHT[conn_id] = flight
        return flight, True


def _release_flight(conn_id: uuid.UUID, flight: _RefreshFlight) -> None:
    with _INFLIGHT_LOCK:
        if _INFLIGHT.get(conn_id) is flight:
            _INFLIGHT.pop(conn_id, None)
    flight.complete()


def _parse_refresh_response(
    resp: httpx.Response,
    *,
    fallback_refresh_token: str,
) -> tuple[str, str, datetime]:
    try:
        payload = resp.json()
    except ValueError as exc:
        raise StravaRefreshError(
            "Malformed Strava token refresh response",
            status_code=resp.status_code,
        ) from exc
    if (
        not isinstance(payload, dict)
        or not payload.get("access_token")
        or "expires_at" not in payload
    ):
        raise StravaRefreshError(
            "Malformed Strava token refresh response",
            status_code=resp.status_code,
        )
    try:
        expires_epoch = int(payload["expires_at"])
    except (TypeError, ValueError) as exc:
        raise StravaRefreshError(
            "Malformed Strava token refresh response",
            status_code=resp.status_code,
        ) from exc
    new_access = str(payload["access_token"])
    new_refresh = str(payload.get("refresh_token") or fallback_refresh_token)
    new_expires_at = datetime.fromtimestamp(expires_epoch, tz=UTC)
    return new_access, new_refresh, new_expires_at


def _build_token_url(settings: Settings) -> str:
    return f"{settings.strava_api_base_url.rstrip('/')}/oauth/token"


def _build_refresh_form(settings: Settings, refresh_token: str) -> dict[str, str]:
    return {
        "client_id": settings.strava_client_id,
        "client_secret": settings.strava_client_secret,
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    }


def _check_response_status(
    resp: httpx.Response,
) -> str:
    if resp.status_code in (408, 429) or 500 <= resp.status_code <= 599:
        raise StravaTransientError(
            f"Failed to refresh Strava access token (status={resp.status_code})"
        )
    if 300 <= resp.status_code < 400:
        raise StravaRefreshError(
            "Unexpected redirect from Strava upstream",
            status_code=resp.status_code,
        )
    if resp.status_code == 200:
        return "ok"
    return "error"


def _is_rotated(
    fresh: _ConnectionSnapshot | None,
    snap: _ConnectionSnapshot,
    current_time: datetime,
) -> bool:
    return (
        fresh is not None
        and fresh.expires_at > current_time + TOKEN_REFRESH_LEEWAY
        and (fresh.access_token_enc, fresh.refresh_token_enc)
        != (snap.access_token_enc, snap.refresh_token_enc)
    )


def _clone_flight_error(exc: Exception) -> Exception:
    message = str(exc)
    if isinstance(exc, StravaRefreshError):
        return StravaRefreshError(message, status_code=exc.status_code)
    if isinstance(exc, SsrfBlockedError):
        return SsrfBlockedError(message)
    if isinstance(exc, StravaTransientError):
        return StravaTransientError(message)
    if isinstance(exc, StravaNotConnectedError):
        return StravaNotConnectedError(message)
    if isinstance(exc, StravaCredentialsUnsetError):
        return StravaCredentialsUnsetError(message)
    if isinstance(exc, StravaOAuthError):
        return StravaOAuthError(message)
    return _unexpected_flight_error(exc)


def _unexpected_flight_error(exc: Exception) -> StravaTransientError:
    # Only the type name: str() of DB and crypto errors can carry SQL text and bound parameters.
    return StravaTransientError(f"Strava token refresh failed unexpectedly ({type(exc).__name__})")


async def _await_flight(flight: _RefreshFlight) -> bool:
    fut = flight.add_async_waiter()
    try:
        await asyncio.wait_for(fut, timeout=_SINGLEFLIGHT_WAIT_SECONDS)
    except TimeoutError:
        return False
    return True


def _resolve_waiter_result(
    *,
    db: Session,
    conn_id: uuid.UUID,
    flight: _RefreshFlight,
    finished: bool,
    settings: Settings,
    current_time: datetime,
) -> tuple[str, _ConnectionSnapshot | None]:
    if finished:
        if flight.error is not None:
            raise _clone_flight_error(flight.error) from flight.error
        if flight.access_token is not None:
            return flight.access_token, flight.snapshot

    fresh = _load_snapshot(db, conn_id=conn_id, user_id=None)
    if fresh is None:
        raise StravaNotConnectedError("Strava account is not connected")
    if fresh.expires_at > current_time + TOKEN_REFRESH_LEEWAY:
        token = decrypt_secret(
            fresh.access_token_enc,
            settings.decoded_encryption_key,
            aad=oauth_aad(fresh.user_id),
        )
        return token, fresh
    raise StravaTransientError("Timed out waiting for in-flight Strava token refresh")


def ensure_valid_strava_access_token(
    *,
    db: Session,
    settings: Settings,
    client_factory: Callable[[], httpx.Client],
    user_id: uuid.UUID | None = None,
    conn: OAuthConnection | None = None,
    now: datetime | None = None,
) -> str:
    """Return a valid Strava access token, refreshing it at most once per connection at a time.

    No database transaction is held across the HTTP call; the rotated token is persisted with a
    compare-and-swap so concurrent refreshers cannot overwrite each other.
    """
    conn_id = conn.id if conn is not None else None
    if conn_id is None and user_id is None:
        raise ValueError("Either user_id or conn must be provided")

    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    snap = _peek_snapshot(db, conn_id=conn_id, user_id=user_id)
    if snap is None:
        raise StravaNotConnectedError("Strava account is not connected")

    key = settings.decoded_encryption_key
    aad = oauth_aad(snap.user_id)
    if snap.expires_at > current_time + TOKEN_REFRESH_LEEWAY:
        _sync_caller_conn(conn, snap)
        return decrypt_secret(snap.access_token_enc, key, aad=aad)

    if not settings.strava_client_id or not settings.strava_client_secret:
        raise StravaCredentialsUnsetError("Strava client credentials are not configured")

    flight, is_leader = _acquire_flight(snap.conn_id)
    if not is_leader:
        finished = flight.done.wait(timeout=_SINGLEFLIGHT_WAIT_SECONDS)
        token, result_snap = _resolve_waiter_result(
            db=db,
            conn_id=snap.conn_id,
            flight=flight,
            finished=finished,
            settings=settings,
            current_time=current_time,
        )
        _sync_caller_conn(conn, result_snap)
        return token

    try:
        fresh_check = _load_snapshot(db, conn_id=snap.conn_id, user_id=None)
        if fresh_check is None:
            raise StravaNotConnectedError("Strava account is not connected")
        if fresh_check.expires_at > current_time + TOKEN_REFRESH_LEEWAY:
            token = decrypt_secret(fresh_check.access_token_enc, key, aad=aad)
            flight.access_token = token
            flight.snapshot = fresh_check
            _sync_caller_conn(conn, fresh_check)
            return token
        snap = fresh_check

        url = _build_token_url(settings)
        for attempt in range(_REFRESH_ATTEMPTS):
            refresh_token = decrypt_secret(snap.refresh_token_enc, key, aad=aad)
            validate_outbound_url(
                url,
                allowed_hosts=settings.strava_allowed_hosts,
                resolve_dns=True,
            )
            with client_factory() as client:
                try:
                    resp = client.post(
                        url,
                        data=_build_refresh_form(settings, refresh_token),
                        follow_redirects=False,
                    )
                except httpx.HTTPError as exc:
                    logger.warning(
                        "Strava token refresh HTTP request failed: %s",
                        type(exc).__name__,
                    )
                    raise StravaTransientError("Strava upstream request failed") from exc

            status_kind = _check_response_status(resp)
            if status_kind == "error":
                fresh = _load_snapshot(db, conn_id=snap.conn_id, user_id=None)
                for _ in range(_ROTATION_POLL_ATTEMPTS):
                    if _is_rotated(fresh, snap, current_time):
                        break
                    time.sleep(_ROTATION_POLL_INTERVAL_SECONDS)
                    fresh = _load_snapshot(db, conn_id=snap.conn_id, user_id=None)
                if fresh is not None and _is_rotated(fresh, snap, current_time):
                    token = decrypt_secret(fresh.access_token_enc, key, aad=aad)
                    flight.access_token = token
                    flight.snapshot = fresh
                    _sync_caller_conn(conn, fresh)
                    return token
                raise StravaRefreshError(
                    f"Failed to refresh Strava access token (status={resp.status_code})",
                    status_code=resp.status_code,
                )

            new_access, new_refresh, new_expires_at = _parse_refresh_response(
                resp,
                fallback_refresh_token=refresh_token,
            )
            new_access_enc = encrypt_secret(new_access, key, aad=aad)
            new_refresh_enc = encrypt_secret(new_refresh, key, aad=aad)

            committed, result_snap = _commit_cas_update(
                db,
                snap=snap,
                new_access_enc=new_access_enc,
                new_refresh_enc=new_refresh_enc,
                new_expires_at=new_expires_at,
            )
            if committed:
                flight.access_token = new_access
                flight.snapshot = result_snap
                _sync_caller_conn(conn, result_snap)
                return new_access

            if result_snap is None:
                raise StravaNotConnectedError("Strava account is not connected")
            if result_snap.expires_at > current_time + TOKEN_REFRESH_LEEWAY:
                winner_token = decrypt_secret(result_snap.access_token_enc, key, aad=aad)
                flight.access_token = winner_token
                flight.snapshot = result_snap
                _sync_caller_conn(conn, result_snap)
                return winner_token
            if attempt == 0:
                snap = result_snap
                continue
            raise StravaRefreshError("Concurrent Strava token refresh conflict")

        raise StravaRefreshError("Concurrent Strava token refresh conflict")
    except (StravaOAuthError, SsrfBlockedError) as exc:
        flight.error = exc
        raise
    except Exception as exc:
        wrapped = _unexpected_flight_error(exc)
        flight.error = wrapped
        raise wrapped from exc
    except BaseException:
        flight.error = StravaTransientError("In-flight Strava token refresh was interrupted")
        raise
    finally:
        _release_flight(snap.conn_id, flight)


async def aensure_valid_strava_access_token(
    *,
    db: Session,
    settings: Settings,
    client_factory: Callable[[], httpx.AsyncClient],
    user_id: uuid.UUID | None = None,
    conn: OAuthConnection | None = None,
    now: datetime | None = None,
) -> str:
    """Async variant of `ensure_valid_strava_access_token`; blocking work runs in worker threads."""
    conn_id = conn.id if conn is not None else None
    if conn_id is None and user_id is None:
        raise ValueError("Either user_id or conn must be provided")

    current_time = ensure_utc(now) if now is not None else datetime.now(UTC)
    snap = await asyncio.to_thread(
        _peek_snapshot,
        db,
        conn_id=conn_id,
        user_id=user_id,
    )
    if snap is None:
        raise StravaNotConnectedError("Strava account is not connected")

    key = settings.decoded_encryption_key
    aad = oauth_aad(snap.user_id)
    if snap.expires_at > current_time + TOKEN_REFRESH_LEEWAY:
        _sync_caller_conn(conn, snap)
        return decrypt_secret(snap.access_token_enc, key, aad=aad)

    if not settings.strava_client_id or not settings.strava_client_secret:
        raise StravaCredentialsUnsetError("Strava client credentials are not configured")

    flight, is_leader = _acquire_flight(snap.conn_id)
    if not is_leader:
        finished = await _await_flight(flight)
        token, result_snap = await asyncio.to_thread(
            _resolve_waiter_result,
            db=db,
            conn_id=snap.conn_id,
            flight=flight,
            finished=finished,
            settings=settings,
            current_time=current_time,
        )
        _sync_caller_conn(conn, result_snap)
        return token

    try:
        fresh_check = await asyncio.to_thread(
            _load_snapshot,
            db,
            conn_id=snap.conn_id,
            user_id=None,
        )
        if fresh_check is None:
            raise StravaNotConnectedError("Strava account is not connected")
        if fresh_check.expires_at > current_time + TOKEN_REFRESH_LEEWAY:
            token = decrypt_secret(fresh_check.access_token_enc, key, aad=aad)
            flight.access_token = token
            flight.snapshot = fresh_check
            _sync_caller_conn(conn, fresh_check)
            return token
        snap = fresh_check

        url = _build_token_url(settings)
        for attempt in range(_REFRESH_ATTEMPTS):
            refresh_token = decrypt_secret(snap.refresh_token_enc, key, aad=aad)
            await asyncio.to_thread(
                validate_outbound_url,
                url,
                allowed_hosts=settings.strava_allowed_hosts,
                resolve_dns=True,
            )
            async with client_factory() as client:
                try:
                    resp = await client.post(
                        url,
                        data=_build_refresh_form(settings, refresh_token),
                        follow_redirects=False,
                    )
                except httpx.HTTPError as exc:
                    logger.warning(
                        "Strava token refresh HTTP request failed: %s",
                        type(exc).__name__,
                    )
                    raise StravaTransientError("Strava upstream request failed") from exc

            status_kind = _check_response_status(resp)
            if status_kind == "error":
                fresh = await asyncio.to_thread(
                    _load_snapshot,
                    db,
                    conn_id=snap.conn_id,
                    user_id=None,
                )
                for _ in range(_ROTATION_POLL_ATTEMPTS):
                    if _is_rotated(fresh, snap, current_time):
                        break
                    await asyncio.sleep(_ROTATION_POLL_INTERVAL_SECONDS)
                    fresh = await asyncio.to_thread(
                        _load_snapshot,
                        db,
                        conn_id=snap.conn_id,
                        user_id=None,
                    )
                if fresh is not None and _is_rotated(fresh, snap, current_time):
                    token = decrypt_secret(fresh.access_token_enc, key, aad=aad)
                    flight.access_token = token
                    flight.snapshot = fresh
                    _sync_caller_conn(conn, fresh)
                    return token
                raise StravaRefreshError(
                    f"Failed to refresh Strava access token (status={resp.status_code})",
                    status_code=resp.status_code,
                )

            new_access, new_refresh, new_expires_at = _parse_refresh_response(
                resp,
                fallback_refresh_token=refresh_token,
            )
            new_access_enc = encrypt_secret(new_access, key, aad=aad)
            new_refresh_enc = encrypt_secret(new_refresh, key, aad=aad)

            committed, result_snap = await asyncio.to_thread(
                _commit_cas_update,
                db,
                snap=snap,
                new_access_enc=new_access_enc,
                new_refresh_enc=new_refresh_enc,
                new_expires_at=new_expires_at,
            )
            if committed:
                flight.access_token = new_access
                flight.snapshot = result_snap
                _sync_caller_conn(conn, result_snap)
                return new_access

            if result_snap is None:
                raise StravaNotConnectedError("Strava account is not connected")
            if result_snap.expires_at > current_time + TOKEN_REFRESH_LEEWAY:
                winner_token = decrypt_secret(result_snap.access_token_enc, key, aad=aad)
                flight.access_token = winner_token
                flight.snapshot = result_snap
                _sync_caller_conn(conn, result_snap)
                return winner_token
            if attempt == 0:
                snap = result_snap
                continue
            raise StravaRefreshError("Concurrent Strava token refresh conflict")

        raise StravaRefreshError("Concurrent Strava token refresh conflict")
    except (StravaOAuthError, SsrfBlockedError) as exc:
        flight.error = exc
        raise
    except Exception as exc:
        wrapped = _unexpected_flight_error(exc)
        flight.error = wrapped
        raise wrapped from exc
    except BaseException:
        flight.error = StravaTransientError("In-flight Strava token refresh was interrupted")
        raise
    finally:
        _release_flight(snap.conn_id, flight)
