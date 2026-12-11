"""Browser-backed render invocation for a single manifest."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from trip_worker.config import WorkerSettings
from trip_worker.manifest import (
    RenderManifest,
)
from trip_worker.render.models import RenderCallable
from trip_worker.renderer import (
    RenderCancelledError,
    WarmPlaywrightHost,
)


def _render_fn_accepts_browser(render_fn: Callable[..., Any]) -> bool:
    params = inspect.signature(render_fn).parameters
    return "browser" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _invoke_render_fn(
    render_fn: Callable[..., Any],
    manifest: RenderManifest,
    output_mp4_path: Path,
    settings: WorkerSettings,
    *,
    on_progress: Callable[[int, int], bool] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    frame_start: int = 0,
    frame_end: int | None = None,
    preroll_frames: int = 0,
    photo_assets: Mapping[str, bytes] | None = None,
    gop_aligned: bool = False,
    browser: Any = None,
) -> Any:
    sig = inspect.signature(render_fn)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

    kwargs: dict[str, Any] = {
        "on_progress": on_progress,
        "is_cancelled": is_cancelled,
    }
    optional_kwargs: dict[str, Any] = {
        "frame_start": frame_start,
        "frame_end": frame_end,
        "preroll_frames": preroll_frames,
        "photo_assets": photo_assets,
        "gop_aligned": gop_aligned,
    }
    if browser is not None:
        optional_kwargs["browser"] = browser
    for k, v in optional_kwargs.items():
        if accepts_var_kw or k in params:
            kwargs[k] = v

    return render_fn(manifest, output_mp4_path, settings, **kwargs)


def _execute_render(
    render_fn: RenderCallable,
    manifest: RenderManifest,
    output_mp4_path: Path,
    settings: WorkerSettings,
    *,
    browser_host: WarmPlaywrightHost | None = None,
    on_progress: Callable[[int, int], bool] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    frame_start: int = 0,
    frame_end: int | None = None,
    preroll_frames: int = 0,
    photo_assets: Mapping[str, bytes] | None = None,
    gop_aligned: bool = False,
) -> Any:
    if browser_host is None:
        return asyncio.run(
            _invoke_render_fn(
                render_fn,
                manifest,
                output_mp4_path,
                settings,
                on_progress=on_progress,
                is_cancelled=is_cancelled,
                frame_start=frame_start,
                frame_end=frame_end,
                preroll_frames=preroll_frames,
                photo_assets=photo_assets,
                gop_aligned=gop_aligned,
            )
        )

    async def _run_with_warm_host() -> Any:
        if not _render_fn_accepts_browser(render_fn):
            return await _invoke_render_fn(
                render_fn,
                manifest,
                output_mp4_path,
                settings,
                on_progress=on_progress,
                is_cancelled=is_cancelled,
                frame_start=frame_start,
                frame_end=frame_end,
                preroll_frames=preroll_frames,
                photo_assets=photo_assets,
                gop_aligned=gop_aligned,
            )
        browser = await browser_host.acquire_browser()
        try:
            return await _invoke_render_fn(
                render_fn,
                manifest,
                output_mp4_path,
                settings,
                on_progress=on_progress,
                is_cancelled=is_cancelled,
                frame_start=frame_start,
                frame_end=frame_end,
                preroll_frames=preroll_frames,
                photo_assets=photo_assets,
                gop_aligned=gop_aligned,
                browser=browser,
            )
        except RenderCancelledError:
            if not browser.is_connected():
                await browser_host.reset_browser()
            raise
        except Exception:
            await browser_host.reset_browser()
            raise

    return browser_host.run_coro(_run_with_warm_host())
