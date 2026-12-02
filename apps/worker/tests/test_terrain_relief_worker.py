from __future__ import annotations

import logging
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from trip_telemetry import RenderSpecV2
from trip_worker import (
    ManifestPoint,
    ManifestStage,
    RenderError,
    RenderManifest,
    WorkerSettings,
    make_ssrf_route_handler,
    render_manifest_with_page,
)
from trip_worker import renderer as renderer_mod


def _sample_manifest(total_frames: int = 2) -> RenderManifest:
    return RenderManifest(
        job_id=str(uuid.uuid4()),
        project_id=str(uuid.uuid4()),
        project_title="Alpine Relief Loop",
        spec=RenderSpecV2(
            resolution="1280x720",
            fps=30,
            duration_seconds=5.0,
        ),
        width=1280,
        height=720,
        fps=30,
        duration_s=5.0,
        total_frames=total_frames,
        is_preview=False,
        stages=[
            ManifestStage(
                id=str(uuid.uuid4()),
                name="Stage 1",
                day_index=1,
                stage_order=0,
                color="#F97316",
                transition="none",
                distance_m=1500.0,
                elevation_gain_m=120.0,
                moving_seconds=300.0,
                elapsed_seconds=320.0,
                has_timestamps=True,
                points=[
                    ManifestPoint(
                        lat=46.5,
                        lon=7.9,
                        lon_unwrapped=7.9,
                        elev_m=1800.0,
                        cum_dist_m=0.0,
                        speed_mps=5.0,
                        grade_pct=0.0,
                        elapsed_s=0.0,
                        ts_utc="2024-06-01T08:00:00Z",
                        segment_idx=0,
                    )
                ],
            )
        ],
    )


class _FakeRoute:
    def __init__(self, url: str, *, method: str = "GET") -> None:
        self.request = type(
            "Req", (), {"url": url, "method": method, "all_headers": self._headers}
        )()
        self.continued = False
        self.aborted_reason: str | None = None
        self.fulfilled: dict[str, Any] | None = None

    async def _headers(self) -> dict[str, str]:
        return {}

    async def continue_(self) -> None:
        self.continued = True

    async def abort(self, error_code: str = "failed") -> None:
        self.aborted_reason = error_code

    async def fulfill(self, **kwargs: Any) -> None:
        self.fulfilled = kwargs


class _FakePage:
    def __init__(self, *, js_frame_count: int, route_urls: list[str]) -> None:
        self.js_frame_count = js_frame_count
        self.route_urls = route_urls
        self.routes: list[tuple[str, Any]] = []
        self.route_calls: list[_FakeRoute] = []
        self.frames_rendered: list[int] = []

    def on(self, _event: str, _handler: Any) -> None:
        return None

    async def route(self, pattern: str, handler: Any) -> None:
        self.routes.append((pattern, handler))

    async def unroute(self, _pattern: str, _handler: Any) -> None:
        return None

    async def add_init_script(self, _script: str) -> None:
        return None

    async def goto(self, _url: str, **_kwargs: Any) -> None:
        handler = self.routes[-1][1]
        for route_url in self.route_urls:
            route = _FakeRoute(route_url)
            self.route_calls.append(route)
            await handler(route)

    async def wait_for_function(self, _expr: str, **_kwargs: Any) -> None:
        return None

    async def evaluate(self, expr: str, arg: Any = None) -> Any:
        if "getFrameCount" in expr:
            return self.js_frame_count
        if "setFrame" in expr:
            self.frames_rendered.append(int(arg))
            return None
        return None

    async def screenshot(self, **_kwargs: Any) -> bytes:
        idx = self.frames_rendered[-1]
        return f"FRAME_{idx}".encode()


class _FakeEncoder:
    def __init__(self) -> None:
        self.started = False
        self.finished = False
        self.aborted = False
        self.frames: list[bytes] = []

    def start(self) -> None:
        self.started = True

    def write_frame(self, frame_bytes: bytes) -> None:
        self.frames.append(frame_bytes)

    def finish(self, *, timeout_seconds: float = 300.0) -> Path:
        _ = timeout_seconds
        self.finished = True
        return Path("/tmp/out.mp4")

    def abort(self) -> None:
        self.aborted = True


def test_worker_settings_default_map_tile_allowlist_includes_terrarium_s3(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MAP_TILE_ALLOWLIST", raising=False)

    settings = WorkerSettings()

    assert "https://tiles.openfreemap.org" in settings.map_tile_allowlist_raw
    assert "https://s3.amazonaws.com" in settings.map_tile_allowlist_raw
    assert settings.allowed_external_hosts == frozenset(
        {"tiles.openfreemap.org", "s3.amazonaws.com"}
    )


async def test_optional_terrarium_dem_transport_failure_degrades_gracefully(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sleep_delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    monkeypatch.setattr(renderer_mod.asyncio, "sleep", _fake_sleep)

    attempts = 0

    class _TimeoutTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            raise httpx.ReadTimeout("timed out", request=request)

    monkeypatch.setattr(
        renderer_mod,
        "build_pinned_external_http_client",
        lambda *, resolve_dns=True, **_kwargs: httpx.AsyncClient(
            transport=_TimeoutTransport(),
            follow_redirects=False,
            trust_env=False,
        ),
    )

    settings = WorkerSettings(render_base_url="http://web:8080", lease_renew_interval_frames=1)
    page = _FakePage(
        js_frame_count=2,
        route_urls=["https://s3.amazonaws.com/elevation-tiles-prod/terrarium/12/2138/1445.png"],
    )
    encoder = _FakeEncoder()

    with caplog.at_level(logging.WARNING, logger="trip_worker.renderer"):
        rendered = await render_manifest_with_page(
            page,  # type: ignore[arg-type]
            _sample_manifest(total_frames=2),
            encoder,  # type: ignore[arg-type]
            settings,
            is_cancelled=lambda: False,
            resolve_dns=False,
        )

    assert rendered == 2
    assert attempts == 2
    assert len(sleep_delays) == 1
    assert encoder.finished is True
    assert page.route_calls[0].continued is False
    assert page.route_calls[0].aborted_reason == "failed"
    assert any(
        getattr(rec, "event", None) == "optional_dem_tile_failed"
        and getattr(rec, "error_type", None) == "ReadTimeout"
        for rec in caplog.records
    )


async def test_optional_terrarium_dem_non_2xx_degrades_gracefully(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sleep_delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    monkeypatch.setattr(renderer_mod.asyncio, "sleep", _fake_sleep)

    request_urls: list[str] = []

    def _transport_handler(request: httpx.Request) -> httpx.Response:
        request_urls.append(str(request.url))
        if request.url.path.endswith("/404.png"):
            return httpx.Response(404, content=b"Not Found")
        return httpx.Response(503, content=b"Service Unavailable")

    monkeypatch.setattr(
        renderer_mod,
        "build_pinned_external_http_client",
        lambda *, resolve_dns=True, **_kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(_transport_handler),
            follow_redirects=False,
            trust_env=False,
        ),
    )

    settings = WorkerSettings(render_base_url="http://web:8080", lease_renew_interval_frames=1)
    page = _FakePage(
        js_frame_count=2,
        route_urls=[
            "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/12/2138/404.png",
            "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/12/2138/503.png",
        ],
    )
    encoder = _FakeEncoder()

    with caplog.at_level(logging.WARNING, logger="trip_worker.renderer"):
        rendered = await render_manifest_with_page(
            page,  # type: ignore[arg-type]
            _sample_manifest(total_frames=2),
            encoder,  # type: ignore[arg-type]
            settings,
            is_cancelled=lambda: False,
            resolve_dns=False,
        )

    assert rendered == 2
    assert encoder.finished is True
    assert len(request_urls) == 3
    assert len(sleep_delays) == 1
    assert all(call.aborted_reason == "failed" for call in page.route_calls)
    assert all(call.continued is False for call in page.route_calls)
    non_2xx_events = [
        getattr(rec, "status_code", None)
        for rec in caplog.records
        if getattr(rec, "event", None) == "optional_dem_tile_non_2xx"
    ]
    assert non_2xx_events == [404, 503]


async def test_required_basemap_tile_failure_remains_fatal_after_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fake_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(renderer_mod.asyncio, "sleep", _fake_sleep)

    attempts = 0

    class _ConnectErrorTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            raise httpx.ConnectError("connection reset", request=request)

    monkeypatch.setattr(
        renderer_mod,
        "build_pinned_external_http_client",
        lambda *, resolve_dns=True, **_kwargs: httpx.AsyncClient(
            transport=_ConnectErrorTransport(),
            follow_redirects=False,
            trust_env=False,
        ),
    )

    settings = WorkerSettings(render_base_url="http://web:8080", lease_renew_interval_frames=1)
    page = _FakePage(
        js_frame_count=2,
        route_urls=["https://tiles.openfreemap.org/styles/liberty"],
    )

    with pytest.raises(RenderError, match="External map request failed 1 time"):
        await render_manifest_with_page(
            page,  # type: ignore[arg-type]
            _sample_manifest(total_frames=2),
            _FakeEncoder(),  # type: ignore[arg-type]
            settings,
            is_cancelled=lambda: False,
            resolve_dns=False,
        )

    assert attempts == 2
    assert page.route_calls[0].aborted_reason == "failed"


async def test_bounded_transient_retry_succeeds_for_idempotent_get_and_skips_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleep_delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    monkeypatch.setattr(renderer_mod.asyncio, "sleep", _fake_sleep)

    counts: dict[str, int] = {}

    def _transport_handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.method}:{request.url}"
        counts[key] = counts.get(key, 0) + 1
        if request.url.path.startswith("/elevation-tiles-prod/terrarium/"):
            if counts[key] == 1:
                raise httpx.ConnectError("transient reset", request=request)
            return httpx.Response(200, headers={"content-type": "image/png"}, content=b"PNG_DEM")
        if request.method == "GET":
            if counts[key] == 1:
                return httpx.Response(503, content=b"unavailable")
            return httpx.Response(
                200, headers={"content-type": "application/json"}, content=b'{"ok":true}'
            )
        return httpx.Response(503, content=b"")

    failures: list[str] = []
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_transport_handler),
        follow_redirects=False,
    ) as client:
        handler = make_ssrf_route_handler(
            render_origin="http://caddy",
            allowed_external_hosts=frozenset({"tiles.openfreemap.org", "s3.amazonaws.com"}),
            resolve_dns=False,
            http_client=client,
            fetch_failures=failures,
        )

        dem_url = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/12/2138/1445.png"
        dem_route = _FakeRoute(dem_url, method="GET")
        await handler(dem_route)  # type: ignore[arg-type]
        assert dem_route.continued is False
        assert dem_route.fulfilled is not None
        assert dem_route.fulfilled["status"] == 200
        assert dem_route.fulfilled["body"] == b"PNG_DEM"
        assert counts[f"GET:{dem_url}"] == 2

        basemap_url = "https://tiles.openfreemap.org/styles/liberty"
        basemap_route = _FakeRoute(basemap_url, method="GET")
        await handler(basemap_route)  # type: ignore[arg-type]
        assert basemap_route.continued is False
        assert basemap_route.fulfilled is not None
        assert basemap_route.fulfilled["status"] == 200
        assert basemap_route.fulfilled["body"] == b'{"ok":true}'
        assert counts[f"GET:{basemap_url}"] == 2

        head_route = _FakeRoute(basemap_url, method="HEAD")
        await handler(head_route)  # type: ignore[arg-type]
        assert head_route.continued is False
        assert head_route.fulfilled is not None
        assert head_route.fulfilled["status"] == 503
        assert counts[f"HEAD:{basemap_url}"] == 1

    assert failures == []
    assert len(sleep_delays) == 2
