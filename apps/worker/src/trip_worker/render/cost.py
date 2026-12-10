"""Cost event recording for locally rendered jobs."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, suppress
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

import psycopg

from trip_worker import runner as _runner
from trip_worker.config import WorkerSettings
from trip_worker.render.log import logger
from trip_worker.render.models import DbConnection
from trip_worker.render.sql import JOB_COST_METRICS_SQL


def _record_local_render_cost_on_conn(
    conn: DbConnection,
    *,
    job_id: uuid.UUID,
    project_id: uuid.UUID,
    status: str,
    duration_ms: int,
    settings: WorkerSettings,
    chunks: int = 1,
) -> None:
    if status not in {"succeeded", "failed", "cancelled"}:
        return
    try:
        clamped_ms = max(0, int(duration_ms))
        chunk_count = max(1, int(chunks))
        rate = Decimal(str(settings.cost_local_render_hour_usd))
        raw_cost = (Decimal(clamped_ms) / Decimal(3_600_000)) * rate
        cost_usd = (
            Decimal("0.000000")
            if raw_cost <= 0
            else raw_cost.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        )
        usage_json = json.dumps({"wall_duration_ms": clamped_ms, "chunks": chunk_count})
        rate_card_json = json.dumps({"local_render_hour_usd": str(rate)})
        idem_key = f"render_compute:{job_id}"
        credits_charged = 0
        cur = conn.execute(
            "SELECT credits_charged FROM render_jobs WHERE id = %(job_id)s",
            {"job_id": job_id},
        )
        row = cur.fetchone()
        job_credits = max(0, int(row[0])) if row is not None and row[0] is not None else 0
        if status == "succeeded":
            credits_charged = job_credits
        elif status == "cancelled" and job_credits > 0:
            refund_cur = conn.execute(
                "SELECT 1 FROM credit_ledger_entries "
                "WHERE idempotency_key = %(idempotency_key)s LIMIT 1",
                {"idempotency_key": f"render_refund:{job_id}"},
            )
            if refund_cur.fetchone() is None:
                credits_charged = job_credits
        insert_cur = conn.execute(
            """
            INSERT INTO usage_cost_events (
                id,
                occurred_at,
                cost_category,
                project_id,
                source_job_id,
                idempotency_key,
                backend_or_provider,
                terminal_status,
                is_cache_hit,
                credits_charged,
                duration_ms,
                cost_usd,
                usage_json,
                rate_card_json
            )
            VALUES (
                %(id)s,
                %(occurred_at)s,
                'render_compute',
                %(project_id)s,
                %(source_job_id)s,
                %(idempotency_key)s,
                'local',
                %(terminal_status)s,
                FALSE,
                %(credits_charged)s,
                %(duration_ms)s,
                %(cost_usd)s,
                %(usage_json)s::jsonb,
                %(rate_card_json)s::jsonb
            )
            ON CONFLICT (idempotency_key) DO NOTHING
            """,
            {
                "id": uuid.uuid4(),
                "occurred_at": datetime.now(UTC),
                "project_id": project_id,
                "source_job_id": job_id,
                "idempotency_key": idem_key,
                "terminal_status": status,
                "credits_charged": credits_charged,
                "duration_ms": clamped_ms,
                "cost_usd": cost_usd,
                "usage_json": usage_json,
                "rate_card_json": rate_card_json,
            },
        )
        inserted = int(insert_cur.rowcount or 0) > 0
        conn.commit()
        if inserted:
            _runner.record_cost_event(
                service="worker",
                category="render_compute",
                project_id=project_id,
                source_job_id=job_id,
                backend_or_provider="local",
                status=status,
                cost_usd=str(cost_usd),
                credits_charged=credits_charged,
                is_cache_hit=False,
            )
    except (psycopg.OperationalError, psycopg.InterfaceError):
        raise
    except Exception:
        with suppress(Exception):
            conn.rollback()
        logger.warning(
            "Best-effort local render cost recording skipped for %s",
            job_id,
            exc_info=True,
        )


def _record_job_cost_with_metrics_on_conn(
    conn: DbConnection,
    *,
    job_id: uuid.UUID,
    project_id: uuid.UUID,
    status: str,
    fallback_duration_ms: int,
    fallback_chunks: int,
    settings: WorkerSettings,
) -> None:
    if status not in {"succeeded", "failed", "cancelled"}:
        return
    duration_ms = max(0, int(fallback_duration_ms))
    chunks = max(1, int(fallback_chunks))
    try:
        row = conn.execute(JOB_COST_METRICS_SQL, {"job_id": job_id}).fetchone()
        if row is not None:
            if row[0] is not None:
                duration_ms = max(duration_ms, int(row[0]))
            if row[1] is not None:
                chunks = max(chunks, int(row[1]))
    except (psycopg.OperationalError, psycopg.InterfaceError):
        raise
    except Exception:
        with suppress(Exception):
            conn.rollback()
        logger.warning(
            "Best-effort job cost metrics lookup skipped for %s",
            job_id,
            exc_info=True,
        )
    _record_local_render_cost_on_conn(
        conn,
        job_id=job_id,
        project_id=project_id,
        status=status,
        duration_ms=duration_ms,
        settings=settings,
        chunks=chunks,
    )


def _record_local_render_cost_best_effort(
    conn_factory: Callable[[], AbstractContextManager[DbConnection]],
    *,
    job_id: uuid.UUID,
    project_id: uuid.UUID,
    status: str,
    duration_ms: int,
    settings: WorkerSettings,
    chunks: int = 1,
) -> None:
    if status not in {"succeeded", "failed", "cancelled"}:
        return
    try:
        with conn_factory() as conn:
            _record_local_render_cost_on_conn(
                conn,
                job_id=job_id,
                project_id=project_id,
                status=status,
                duration_ms=duration_ms,
                settings=settings,
                chunks=chunks,
            )
    except Exception:
        logger.warning(
            "Best-effort local render cost recording skipped for %s",
            job_id,
            exc_info=True,
        )
