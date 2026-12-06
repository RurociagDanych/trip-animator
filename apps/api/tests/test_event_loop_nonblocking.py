from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from trip_api.db import RenderJob
from trip_api.google_oidc import (
    GOOGLE_OIDC_COOKIE_NAME,
    GOOGLE_OIDC_STATE_TTL_SECONDS,
    GoogleIdentityClaims,
    GoogleOidcState,
    encode_oidc_state_cookie,
)
from trip_api.routers import auth as auth_router

if TYPE_CHECKING:
    from conftest import HarnessFactory


def _track_sql_threads(engine: Engine) -> tuple[list[int], Callable[[], None]]:
    recorded: list[int] = []

    def _before_cursor_execute(
        conn: Any,
        cursor: Any,
        statement: Any,
        parameters: Any,
        context: Any,
        executemany: Any,
    ) -> None:
        recorded.append(threading.get_ident())

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)

    def _detach() -> None:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)

    return recorded, _detach


def test_ready_and_metrics_run_db_io_off_event_loop(make_harness: HarnessFactory) -> None:
    h = make_harness()
    sql_threads, detach = _track_sql_threads(h.engine)

    async def _exercise() -> tuple[int, list[int], list[int]]:
        loop_tid = threading.get_ident()
        transport = httpx.ASGITransport(app=h.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            sql_threads.clear()
            ready_resp = await client.get("/ready")
            assert ready_resp.status_code == 200
            ready_tids = list(sql_threads)

            sql_threads.clear()
            metrics_resp = await client.get("/metrics")
            assert metrics_resp.status_code == 200
            metrics_tids = list(sql_threads)

        return loop_tid, ready_tids, metrics_tids

    try:
        loop_tid, ready_tids, metrics_tids = asyncio.run(_exercise())
    finally:
        detach()

    assert ready_tids
    assert loop_tid not in ready_tids
    assert metrics_tids
    assert loop_tid not in metrics_tids


def test_register_and_forgot_password_run_db_io_off_event_loop(
    make_harness: HarnessFactory,
) -> None:
    h = make_harness(registration_enabled=True)
    h.create_user("existing-nonblocking@example.com")
    sql_threads, detach = _track_sql_threads(h.engine)

    async def _exercise() -> tuple[int, list[int], list[int]]:
        loop_tid = threading.get_ident()
        transport = httpx.ASGITransport(app=h.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            sql_threads.clear()
            reg_resp = await client.post(
                "/api/v1/auth/register",
                json={
                    "email": "new-nonblocking@example.com",
                    "display_name": "New User",
                    "password": "very-strong-password-123",
                },
            )
            assert reg_resp.status_code == 202
            reg_tids = list(sql_threads)

            sql_threads.clear()
            forgot_resp = await client.post(
                "/api/v1/auth/forgot-password",
                json={"email": "existing-nonblocking@example.com"},
            )
            assert forgot_resp.status_code == 202
            forgot_tids = list(sql_threads)

        return loop_tid, reg_tids, forgot_tids

    try:
        loop_tid, reg_tids, forgot_tids = asyncio.run(_exercise())
    finally:
        detach()

    assert reg_tids
    assert loop_tid not in reg_tids
    assert forgot_tids
    assert loop_tid not in forgot_tids


def test_google_auth_callback_runs_db_io_off_event_loop(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = make_harness(
        registration_enabled=True,
        google_auth_client_id="test-google-client-id",
        google_auth_client_secret="test-google-client-secret",
        google_auth_redirect_uri="http://localhost:5173/auth/google/callback",
    )

    async def _fake_exchange(**_: Any) -> GoogleIdentityClaims:
        return GoogleIdentityClaims(
            subject="google-sub-nonblocking-1",
            email="google-nonblocking@example.com",
            display_name="Google User",
        )

    monkeypatch.setattr(auth_router, "exchange_google_code", _fake_exchange)

    state_val = "test-oidc-state-token"
    cookie_val = encode_oidc_state_cookie(
        GoogleOidcState(
            state=state_val,
            nonce="test-nonce",
            code_verifier="test-verifier",
            expires_at=int(datetime.now(UTC).timestamp()) + GOOGLE_OIDC_STATE_TTL_SECONDS,
        ),
        h.settings,
    )

    sql_threads, detach = _track_sql_threads(h.engine)

    async def _exercise() -> tuple[int, list[int]]:
        loop_tid = threading.get_ident()
        transport = httpx.ASGITransport(app=h.app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            cookies={GOOGLE_OIDC_COOKIE_NAME: cookie_val},
        ) as client:
            sql_threads.clear()
            resp = await client.post(
                "/api/v1/auth/google/callback",
                json={"code": "fake-code", "state": state_val},
            )
            assert resp.status_code == 200
            assert resp.json()["user"]["email"] == "google-nonblocking@example.com"
            return loop_tid, list(sql_threads)

    try:
        loop_tid, callback_tids = asyncio.run(_exercise())
    finally:
        detach()

    assert callback_tids
    assert loop_tid not in callback_tids


def test_delete_account_runs_db_io_off_event_loop(make_harness: HarnessFactory) -> None:
    h = make_harness()
    h.create_user("delete-nonblocking@example.com", password="correct-horse-battery-staple")
    sql_threads, detach = _track_sql_threads(h.engine)

    async def _exercise() -> tuple[int, list[int]]:
        loop_tid = threading.get_ident()
        transport = httpx.ASGITransport(app=h.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            login_resp = await client.post(
                "/api/v1/auth/login",
                json={
                    "email": "delete-nonblocking@example.com",
                    "password": "correct-horse-battery-staple",
                },
            )
            assert login_resp.status_code == 200
            csrf_token = str(login_resp.json()["csrf_token"])

            sql_threads.clear()
            del_resp = await client.request(
                "DELETE",
                "/api/v1/auth/me",
                json={"current_password": "correct-horse-battery-staple"},
                headers={"X-CSRF-Token": csrf_token},
            )
            assert del_resp.status_code == 204
            return loop_tid, list(sql_threads)

    try:
        loop_tid, delete_tids = asyncio.run(_exercise())
    finally:
        detach()

    assert delete_tids
    assert loop_tid not in delete_tids


def test_stream_render_events_runs_db_io_off_event_loop(make_harness: HarnessFactory) -> None:
    h = make_harness()
    user = h.create_user("sse-nonblocking@example.com", password="correct-horse-battery-staple")
    sql_threads, detach = _track_sql_threads(h.engine)

    async def _exercise() -> tuple[int, list[int]]:
        loop_tid = threading.get_ident()
        transport = httpx.ASGITransport(app=h.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            login_resp = await client.post(
                "/api/v1/auth/login",
                json={
                    "email": "sse-nonblocking@example.com",
                    "password": "correct-horse-battery-staple",
                },
            )
            assert login_resp.status_code == 200
            csrf_token = str(login_resp.json()["csrf_token"])

            proj_resp = await client.post(
                "/api/v1/projects",
                json={"title": "SSE Nonblocking Trip"},
                headers={"X-CSRF-Token": csrf_token},
            )
            assert proj_resp.status_code == 201
            proj_id = uuid.UUID(proj_resp.json()["id"])

            job_id = uuid.uuid4()
            with h.session_factory() as db:
                db.add(
                    RenderJob(
                        id=job_id,
                        project_id=proj_id,
                        owner_user_id=user.id,
                        idempotency_key="sse-nonblocking-1",
                        idempotency_hash="f" * 64,
                        spec_json={"version": 2},
                        status="succeeded",
                        progress_pct=100,
                    )
                )
                db.commit()

            sql_threads.clear()
            async with client.stream("GET", f"/api/v1/renders/{job_id}/events") as sse:
                assert sse.status_code == 200
                body = ""
                async for chunk in sse.aiter_text():
                    body += chunk
                assert '"status": "succeeded"' in body

            return loop_tid, list(sql_threads)

    try:
        loop_tid, sse_tids = asyncio.run(_exercise())
    finally:
        detach()

    assert sse_tids
    assert loop_tid not in sse_tids


def test_strava_import_rate_limits_run_off_event_loop(make_harness: HarnessFactory) -> None:
    h = make_harness()
    h.create_user("strava-rl-nonblocking@example.com", password="correct-horse-battery-staple")
    rate_limit_threads: list[int] = []

    def _before_cursor_execute(
        conn: Any,
        cursor: Any,
        statement: Any,
        parameters: Any,
        context: Any,
        executemany: Any,
    ) -> None:
        if "rate_limits" in str(statement):
            rate_limit_threads.append(threading.get_ident())

    event.listen(h.engine, "before_cursor_execute", _before_cursor_execute)

    async def _exercise() -> tuple[int, list[int]]:
        loop_tid = threading.get_ident()
        transport = httpx.ASGITransport(app=h.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            login_resp = await client.post(
                "/api/v1/auth/login",
                json={
                    "email": "strava-rl-nonblocking@example.com",
                    "password": "correct-horse-battery-staple",
                },
            )
            assert login_resp.status_code == 200
            headers = {"X-CSRF-Token": str(login_resp.json()["csrf_token"])}
            project = await client.post("/api/v1/projects", json={"title": "RL"}, headers=headers)
            project_id = project.json()["id"]

            rate_limit_threads.clear()
            calls = [
                ("/api/v1/strava/import-all", {}),
                (f"/api/v1/projects/{project_id}/import-strava", {"activity_id": 1}),
                (
                    f"/api/v1/projects/{project_id}/import-strava/batch",
                    {"items": [{"activity_id": 1}]},
                ),
            ]
            for path, payload in calls:
                resp = await client.post(path, json=payload, headers=headers)
                assert resp.status_code == 400
            return loop_tid, list(rate_limit_threads)

    try:
        loop_tid, tids = asyncio.run(_exercise())
    finally:
        event.remove(h.engine, "before_cursor_execute", _before_cursor_execute)

    assert len(tids) >= 3
    assert loop_tid not in tids


def test_upload_rate_limits_run_off_event_loop(make_harness: HarnessFactory) -> None:
    h = make_harness()
    h.create_user("upload-rl-nonblocking@example.com", password="correct-horse-battery-staple")
    rate_limit_threads: list[int] = []

    def _before_cursor_execute(
        conn: Any,
        cursor: Any,
        statement: Any,
        parameters: Any,
        context: Any,
        executemany: Any,
    ) -> None:
        if "rate_limits" in str(statement):
            rate_limit_threads.append(threading.get_ident())

    event.listen(h.engine, "before_cursor_execute", _before_cursor_execute)

    async def _exercise() -> tuple[int, list[int], list[int]]:
        loop_tid = threading.get_ident()
        transport = httpx.ASGITransport(app=h.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            login_resp = await client.post(
                "/api/v1/auth/login",
                json={
                    "email": "upload-rl-nonblocking@example.com",
                    "password": "correct-horse-battery-staple",
                },
            )
            assert login_resp.status_code == 200
            headers = {"X-CSRF-Token": str(login_resp.json()["csrf_token"])}
            project = await client.post("/api/v1/projects", json={"title": "RL"}, headers=headers)
            project_id = project.json()["id"]

            rate_limit_threads.clear()
            await client.post(
                f"/api/v1/projects/{project_id}/photos",
                files={"file": ("p.jpg", b"not-a-jpeg", "image/jpeg")},
                headers=headers,
            )
            photo_tids = list(rate_limit_threads)

            rate_limit_threads.clear()
            await client.post(
                f"/api/v1/projects/{project_id}/gpx",
                files={"file": ("s.gpx", b"<gpx/>", "application/gpx+xml")},
                headers=headers,
            )
            gpx_tids = list(rate_limit_threads)
            return loop_tid, photo_tids, gpx_tids

    try:
        loop_tid, photo_tids, gpx_tids = asyncio.run(_exercise())
    finally:
        event.remove(h.engine, "before_cursor_execute", _before_cursor_execute)

    assert photo_tids
    assert gpx_tids
    assert loop_tid not in photo_tids
    assert loop_tid not in gpx_tids
