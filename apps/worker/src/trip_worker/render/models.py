"""Protocols, claimed-row dataclasses and small parsing helpers for render jobs."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError
from trip_telemetry import (
    SummitNamesUnavailable,
)

from trip_worker.config import WorkerSettings
from trip_worker.encoder import (
    EncoderError,
)
from trip_worker.manifest import (
    RenderManifest,
)
from trip_worker.renderer import (
    RenderError,
    WarmPlaywrightHost,
)


class DbCursor(Protocol):
    @property
    def rowcount(self) -> int: ...

    def fetchone(self) -> tuple[Any, ...] | None: ...
    def fetchall(self) -> list[tuple[Any, ...]]: ...


class DbConnection(Protocol):
    def execute(
        self,
        query: Any,
        params: Mapping[str, Any] | None = None,
    ) -> DbCursor: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...


class RenderCallable(Protocol):
    async def __call__(
        self,
        manifest: RenderManifest,
        output_mp4_path: Path,
        settings: WorkerSettings,
        *,
        on_progress: Callable[[int, int], bool] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> Path: ...


@dataclass(frozen=True)
class ClaimedJob:
    id: uuid.UUID
    project_id: uuid.UUID
    owner_user_id: uuid.UUID
    spec_json: dict[str, object]
    attempt_count: int


@dataclass(frozen=True)
class ClaimedChunk:
    id: uuid.UUID
    render_job_id: uuid.UUID
    chunk_index: int
    start_frame: int
    end_frame: int
    preroll_frames: int
    attempt_count: int


def _parse_uuid(value: Any) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _parse_spec_json(value: Any) -> dict[str, object]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        loaded = json.loads(value)
        if isinstance(loaded, dict):
            return dict(loaded)
    raise ValueError("render_jobs.spec_json must be a JSON object")


def _sanitize_error_message(exc: BaseException) -> str:
    if isinstance(exc, ValidationError):
        return "Invalid render specification"
    if isinstance(exc, SummitNamesUnavailable):
        return SummitNamesUnavailable.MESSAGE
    if isinstance(exc, ValueError):
        detail = str(exc).lower()
        if "zero stages" in detail:
            return "Cannot render a project with zero stages"
        if "zero active telemetry points" in detail or "trim" in detail:
            return "Stage trim window is invalid or excludes all telemetry points"
        if "not found" in detail:
            return "Project or stage data could not be found"
        return "Invalid render job parameters"
    if isinstance(exc, FileNotFoundError):
        return "Required track telemetry artifact is missing"
    if isinstance(exc, EncoderError):
        return "Video encoding or verification failed"
    if isinstance(exc, RenderError):
        return "Map rendering failed in headless browser"
    return "Render worker encountered an internal error"


FrameCountCallable = Callable[[RenderManifest, WorkerSettings, WarmPlaywrightHost | None], int]
