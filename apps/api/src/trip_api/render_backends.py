from __future__ import annotations

import json
import logging
import math
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

import boto3
from botocore.exceptions import ClientError
from trip_telemetry import (
    RenderBundle,
    sign_render_callback,
    verify_render_callback_signature,
)

from trip_api.config import Settings
from trip_api.costs import RemoteExecutionUsage

logger = logging.getLogger(__name__)

RenderBackendName = Literal["local", "aws_sfn_lambda"]
RemoteExecutionState = Literal["queued", "running", "succeeded", "failed", "cancelled"]

_PATH_RE = re.compile(r"(?:/[\w.\-]+){2,}")
_CRED_URL_RE = re.compile(r"://[^/\s@]+@")

__all__ = [
    "AwsSfnLambdaBackend",
    "LocalRenderBackend",
    "RemoteExecutionRef",
    "RemoteExecutionState",
    "RemoteExecutionStatus",
    "RemoteSubmitRequest",
    "RenderBackend",
    "RenderBackendName",
    "build_render_backend",
    "sanitize_remote_error",
    "sign_render_callback",
    "verify_render_callback_signature",
]


def _normalize_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def sanitize_remote_error(raw: object, *, fallback: str = "Remote render failed") -> str:
    text = str(raw or "").strip()
    if not text:
        return fallback
    first_line = text.splitlines()[0].strip()
    redacted = _CRED_URL_RE.sub("://[redacted]@", first_line)
    redacted = _PATH_RE.sub("[path]", redacted)
    return redacted[:300] or fallback


@dataclass(frozen=True, slots=True)
class RemoteSubmitRequest:
    job_id: uuid.UUID
    bundle: RenderBundle
    callback_url: str | None = None
    chunk_threshold_frames: int = 300
    chunk_size_frames: int = 200
    preroll_frames: int = 15


@dataclass(frozen=True, slots=True)
class RemoteExecutionRef:
    execution_id: str
    staging_prefix: str


@dataclass(frozen=True, slots=True)
class RemoteExecutionStatus:
    state: RemoteExecutionState
    progress_pct: int | None = None
    output_key: str | None = None
    thumbnail_key: str | None = None
    error_message: str | None = None
    probe: dict[str, Any] | None = None


class RenderBackend(Protocol):
    name: str
    is_remote: bool

    def submit(self, request: RemoteSubmitRequest) -> RemoteExecutionRef: ...
    def get_status(self, execution_ref: str) -> RemoteExecutionStatus: ...
    def get_execution_usage(self, execution_ref: str) -> RemoteExecutionUsage | None: ...
    def cancel(self, execution_ref: str) -> None: ...
    def download_output(self, execution_ref: str, key: str, dest: Path) -> None: ...
    def cleanup_staging(self, job_id: uuid.UUID) -> None: ...


class LocalRenderBackend:
    name: str = "local"
    is_remote: bool = False

    def submit(self, request: RemoteSubmitRequest) -> RemoteExecutionRef:
        raise RuntimeError(f"LocalRenderBackend does not support remote submit ({request.job_id})")

    def get_status(self, execution_ref: str) -> RemoteExecutionStatus:
        raise RuntimeError(f"LocalRenderBackend does not support get_status ({execution_ref})")

    def get_execution_usage(self, execution_ref: str) -> RemoteExecutionUsage | None:
        _ = execution_ref
        return None

    def cancel(self, execution_ref: str) -> None:
        _ = execution_ref

    def download_output(self, execution_ref: str, key: str, dest: Path) -> None:
        raise RuntimeError(
            f"LocalRenderBackend does not support download_output ({execution_ref}: {key}, {dest})"
        )

    def cleanup_staging(self, job_id: uuid.UUID) -> None:
        _ = job_id


class AwsSfnLambdaBackend:
    name: str = "aws_sfn_lambda"
    is_remote: bool = True

    def __init__(
        self,
        *,
        state_machine_arn: str,
        staging_bucket: str,
        region: str,
        default_lambda_memory_mb: int = 10240,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        endpoint_url: str | None = None,
        s3_client: Any = None,
        sfn_client: Any = None,
    ) -> None:
        self.state_machine_arn = state_machine_arn.strip()
        self.staging_bucket = staging_bucket.strip()
        self.region = region.strip()
        self.default_lambda_memory_mb = max(128, int(default_lambda_memory_mb))
        client_kwargs: dict[str, Any] = {
            "region_name": _normalize_optional_str(region),
            "aws_access_key_id": _normalize_optional_str(access_key_id),
            "aws_secret_access_key": _normalize_optional_str(secret_access_key),
            "endpoint_url": _normalize_optional_str(endpoint_url),
        }
        self._s3 = s3_client if s3_client is not None else boto3.client("s3", **client_kwargs)
        self._sfn = (
            sfn_client if sfn_client is not None else boto3.client("stepfunctions", **client_kwargs)
        )

    def submit(self, request: RemoteSubmitRequest) -> RemoteExecutionRef:
        prefix = f"staging/{request.job_id}"
        manifest_key = f"{prefix}/manifest.json"
        self._s3.put_object(
            Bucket=self.staging_bucket,
            Key=manifest_key,
            Body=request.bundle.manifest.model_dump_json().encode("utf-8"),
            ContentType="application/json",
        )
        photo_keys: dict[str, str] = {}
        for photo_id, data in request.bundle.photo_assets.items():
            photo_key = f"{prefix}/photos/{photo_id}.bin"
            self._s3.put_object(
                Bucket=self.staging_bucket,
                Key=photo_key,
                Body=data,
                ContentType="application/octet-stream",
            )
            photo_keys[photo_id] = photo_key

        execution_name = f"trip-{request.job_id.hex[:24]}-{uuid.uuid4().hex[:8]}"
        sfn_input: dict[str, Any] = {
            "job_id": str(request.job_id),
            "staging_bucket": self.staging_bucket,
            "staging_prefix": prefix,
            "manifest_key": manifest_key,
            "photo_keys": photo_keys,
            "output_key": f"{prefix}/output.mp4",
            "thumbnail_key": f"{prefix}/output.webp",
            "chunk_threshold_frames": request.chunk_threshold_frames,
            "chunk_size_frames": request.chunk_size_frames,
            "preroll_frames": request.preroll_frames,
            "callback_url": request.callback_url or "",
        }
        resp = self._sfn.start_execution(
            stateMachineArn=self.state_machine_arn,
            name=execution_name,
            input=json.dumps(sfn_input, separators=(",", ":")),
        )
        return RemoteExecutionRef(
            execution_id=str(resp["executionArn"]),
            staging_prefix=prefix,
        )

    def get_status(self, execution_ref: str) -> RemoteExecutionStatus:
        resp = self._sfn.describe_execution(executionArn=execution_ref)
        raw_status = str(resp.get("status") or "").upper()
        if raw_status == "RUNNING":
            return RemoteExecutionStatus(state="running")
        if raw_status == "SUCCEEDED":
            parsed: dict[str, Any] = {}
            raw_output = resp.get("output")
            if isinstance(raw_output, str) and raw_output.strip():
                try:
                    loaded = json.loads(raw_output)
                    if isinstance(loaded, dict):
                        parsed = loaded
                except json.JSONDecodeError:
                    parsed = {}
            output_key = parsed.get("output_key")
            thumbnail_key = parsed.get("thumbnail_key")
            probe = parsed.get("probe") if isinstance(parsed.get("probe"), dict) else None
            return RemoteExecutionStatus(
                state="succeeded",
                progress_pct=100,
                output_key=str(output_key) if output_key else None,
                thumbnail_key=str(thumbnail_key) if thumbnail_key else None,
                probe=probe,
            )
        if raw_status == "ABORTED":
            return RemoteExecutionStatus(state="cancelled")
        err_code = str(resp.get("error") or f"Remote execution {raw_status}")
        return RemoteExecutionStatus(
            state="failed",
            error_message=sanitize_remote_error(
                err_code, fallback=f"Remote execution {raw_status}"
            ),
        )

    def get_execution_usage(self, execution_ref: str) -> RemoteExecutionUsage | None:
        events: list[dict[str, Any]] = []
        next_token: str | None = None
        seen_tokens: set[str] = set()
        max_pages = 50
        try:
            for _ in range(max_pages):
                kwargs: dict[str, Any] = {
                    "executionArn": execution_ref,
                    "maxResults": 1000,
                    "includeExecutionData": False,
                }
                if next_token:
                    kwargs["nextToken"] = next_token
                resp = self._sfn.get_execution_history(**kwargs)
                batch = resp.get("events") or []
                if isinstance(batch, list):
                    events.extend(item for item in batch if isinstance(item, dict))
                token = resp.get("nextToken")
                if not token:
                    break
                token_str = str(token)
                if token_str in seen_tokens:
                    break
                seen_tokens.add(token_str)
                next_token = token_str
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            logger.warning(
                "Could not read Step Functions execution history for %s (%s)",
                execution_ref,
                code or type(exc).__name__,
            )
            return None
        except Exception as exc:
            logger.warning(
                "Could not read Step Functions execution history for %s: %s",
                execution_ref,
                type(exc).__name__,
            )
            return None

        return parse_sfn_execution_history(
            events,
            default_lambda_memory_mb=self.default_lambda_memory_mb,
            observed_at=datetime.now(UTC),
        )

    def cancel(self, execution_ref: str) -> None:
        try:
            self._sfn.stop_execution(executionArn=execution_ref, cause="Cancelled by user")
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"ExecutionDoesNotExist", "ExecutionAlreadyStopped"}:
                return
            raise

    def download_output(self, execution_ref: str, key: str, dest: Path) -> None:
        _ = execution_ref
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._s3.download_file(self.staging_bucket, key, str(dest))

    def cleanup_staging(self, job_id: uuid.UUID) -> None:
        prefix = f"staging/{job_id}/"
        try:
            resp = self._s3.list_objects_v2(Bucket=self.staging_bucket, Prefix=prefix)
            contents = resp.get("Contents") or []
            keys = [{"Key": str(item["Key"])} for item in contents if "Key" in item]
            if keys:
                self._s3.delete_objects(
                    Bucket=self.staging_bucket,
                    Delete={"Objects": keys, "Quiet": True},
                )
        except Exception as exc:
            logger.warning("Best-effort staging cleanup failed for job %s: %s", job_id, exc)


_TERMINAL_EXECUTION_EVENTS = frozenset(
    {"ExecutionSucceeded", "ExecutionFailed", "ExecutionAborted", "ExecutionTimedOut"}
)


def parse_sfn_execution_history(
    events: list[dict[str, Any]],
    *,
    default_lambda_memory_mb: int = 10240,
    observed_at: datetime | None = None,
) -> RemoteExecutionUsage | None:
    if not events:
        return None
    transitions = 0
    started_by_id: dict[int, datetime] = {}
    completed_start_ids: set[int] = set()
    invocations = 0
    retries = 0
    billed_ms = 0
    latest_ts: datetime | None = None
    saw_terminal = False

    for event in events:
        event_id = event.get("id")
        prev_id = event.get("previousEventId")
        event_type = str(event.get("type") or "")
        ts = event.get("timestamp")
        if isinstance(ts, datetime) and (latest_ts is None or ts > latest_ts):
            latest_ts = ts

        if event_type in _TERMINAL_EXECUTION_EVENTS:
            saw_terminal = True

        if event_type.endswith("StateEntered"):
            transitions += 1

        if event_type in {"LambdaFunctionStarted", "TaskStarted"}:
            invocations += 1
            if isinstance(event_id, int) and isinstance(ts, datetime):
                started_by_id[event_id] = ts
        elif event_type in {
            "LambdaFunctionSucceeded",
            "LambdaFunctionFailed",
            "LambdaFunctionTimedOut",
            "TaskSucceeded",
            "TaskFailed",
            "TaskTimedOut",
        }:
            if event_type in {
                "LambdaFunctionFailed",
                "LambdaFunctionTimedOut",
                "TaskFailed",
                "TaskTimedOut",
            }:
                retries += 1
            if isinstance(prev_id, int) and prev_id in started_by_id and isinstance(ts, datetime):
                start_ts = started_by_id[prev_id]
                completed_start_ids.add(prev_id)
                delta_ms = max(1, math.ceil((ts - start_ts).total_seconds() * 1000.0))
                billed_ms += delta_ms

    if latest_ts is not None:
        end_ts = latest_ts if saw_terminal else max(latest_ts, observed_at or datetime.now(UTC))
        for start_id, start_ts in started_by_id.items():
            if start_id not in completed_start_ids:
                delta_ms = max(1, math.ceil((end_ts - start_ts).total_seconds() * 1000.0))
                billed_ms += delta_ms

    return RemoteExecutionUsage(
        lambda_invocations=invocations,
        lambda_billed_ms=billed_ms,
        lambda_memory_mb=max(128, int(default_lambda_memory_mb)),
        sfn_state_transitions=transitions,
        retries=retries,
        telemetry_source="sfn_history",
    )


def build_render_backend(settings: Settings) -> RenderBackend:
    if settings.render_backend == "aws_sfn_lambda":
        return AwsSfnLambdaBackend(
            state_machine_arn=settings.render_aws_state_machine_arn,
            staging_bucket=settings.render_aws_staging_bucket,
            region=settings.aws_region,
            default_lambda_memory_mb=settings.cost_aws_lambda_default_memory_mb,
            access_key_id=settings.aws_access_key_id,
            secret_access_key=settings.aws_secret_access_key,
            endpoint_url=settings.render_aws_endpoint_url,
        )
    return LocalRenderBackend()
