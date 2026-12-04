from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal, TypedDict, cast

from sqlalchemy import BigInteger, Table, and_, case, event, func, select
from sqlalchemy import cast as sa_cast
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session
from trip_telemetry.operational_events import record_cost_event

from trip_api.config import Settings
from trip_api.db import UsageCostEvent

logger = logging.getLogger(__name__)

CostCategory = Literal["render_compute", "weather_sync"]
CostTerminalStatus = Literal["succeeded", "failed", "cancelled"]

_QUANT = Decimal("0.000001")
_ZERO = Decimal("0.000000")
_MAX_COST_USD = Decimal("999999.999999")
_RECORDS_PER_WEATHER_DAY = 24
_COST_TABLE = cast(Table, UsageCostEvent.__table__)
_PENDING_COST_EVENTS_KEY = "_pending_cost_events"


class _PendingCostEvent(TypedDict):
    service: str
    category: str
    project_id: uuid.UUID
    source_job_id: uuid.UUID
    backend_or_provider: str
    status: str
    cost_usd: str
    credits_charged: int
    is_cache_hit: bool


def _flush_pending_cost_events(session: Session) -> None:
    pending = cast(
        list[_PendingCostEvent] | None,
        session.info.pop(_PENDING_COST_EVENTS_KEY, None),
    )
    if not pending:
        return
    for payload in pending:
        try:
            record_cost_event(**payload)
        except Exception:
            logger.warning("usage cost operational event emission failed", exc_info=True)


def _clear_pending_cost_events(session: Session) -> None:
    session.info.pop(_PENDING_COST_EVENTS_KEY, None)


event.listen(Session, "after_commit", _flush_pending_cost_events)
event.listen(Session, "after_rollback", _clear_pending_cost_events)


@dataclass(frozen=True, slots=True)
class CostRateCard:
    aws_lambda_gb_second_usd: Decimal = Decimal("0.0000166667")
    aws_lambda_request_usd: Decimal = Decimal("0.0000002")
    aws_sfn_transition_usd: Decimal = Decimal("0.000025")
    aws_lambda_default_memory_mb: int = 10240
    local_render_hour_usd: Decimal = Decimal("0")
    weather_record_usd: Decimal = Decimal("0.0001")

    @classmethod
    def from_settings(cls, settings: Settings) -> CostRateCard:
        return cls(
            aws_lambda_gb_second_usd=Decimal(str(settings.cost_aws_lambda_gb_second_usd)),
            aws_lambda_request_usd=Decimal(str(settings.cost_aws_lambda_request_usd)),
            aws_sfn_transition_usd=Decimal(str(settings.cost_aws_sfn_transition_usd)),
            aws_lambda_default_memory_mb=int(settings.cost_aws_lambda_default_memory_mb),
            local_render_hour_usd=Decimal(str(settings.cost_local_render_hour_usd)),
            weather_record_usd=Decimal(str(settings.cost_weather_record_usd)),
        )


@dataclass(frozen=True, slots=True)
class RemoteExecutionUsage:
    lambda_invocations: int
    lambda_billed_ms: int
    lambda_memory_mb: int
    sfn_state_transitions: int
    retries: int = 0
    telemetry_source: str = "sfn_history"


def _quantize(value: Decimal) -> Decimal:
    if not value.is_finite() or value <= 0:
        return _ZERO
    if value >= _MAX_COST_USD:
        return _MAX_COST_USD
    quantized = value.quantize(_QUANT, rounding=ROUND_HALF_UP)
    return _MAX_COST_USD if quantized > _MAX_COST_USD else quantized


def compute_aws_sfn_lambda_cost(
    usage: RemoteExecutionUsage | None,
    rates: CostRateCard,
) -> tuple[Decimal, dict[str, object], dict[str, object]]:
    rate_card: dict[str, object] = {
        "aws_lambda_gb_second_usd": str(rates.aws_lambda_gb_second_usd),
        "aws_lambda_request_usd": str(rates.aws_lambda_request_usd),
        "aws_sfn_transition_usd": str(rates.aws_sfn_transition_usd),
        "aws_lambda_default_memory_mb": rates.aws_lambda_default_memory_mb,
    }
    if usage is None:
        return (
            _ZERO,
            {
                "lambda_invocations": 0,
                "lambda_billed_ms": 0,
                "lambda_memory_mb": rates.aws_lambda_default_memory_mb,
                "lambda_gb_seconds": "0.000000",
                "sfn_state_transitions": 0,
                "retries": 0,
                "telemetry_source": "fallback_none",
            },
            rate_card,
        )

    raw_mem = (
        usage.lambda_memory_mb if usage.lambda_memory_mb > 0 else rates.aws_lambda_default_memory_mb
    )
    memory_mb = max(128, raw_mem)
    billed_ms = max(0, usage.lambda_billed_ms)
    invocations = max(0, usage.lambda_invocations)
    transitions = max(0, usage.sfn_state_transitions)

    gb_seconds = (Decimal(billed_ms) / Decimal(1000)) * (Decimal(memory_mb) / Decimal(1024))
    lambda_compute_usd = gb_seconds * rates.aws_lambda_gb_second_usd
    lambda_request_usd = Decimal(invocations) * rates.aws_lambda_request_usd
    sfn_usd = Decimal(transitions) * rates.aws_sfn_transition_usd
    total_usd = _quantize(lambda_compute_usd + lambda_request_usd + sfn_usd)

    usage_dict: dict[str, object] = {
        "lambda_invocations": invocations,
        "lambda_billed_ms": billed_ms,
        "lambda_memory_mb": memory_mb,
        "lambda_gb_seconds": str(_quantize(gb_seconds)),
        "sfn_state_transitions": transitions,
        "retries": max(0, usage.retries),
        "telemetry_source": usage.telemetry_source,
        "lambda_compute_usd": str(_quantize(lambda_compute_usd)),
        "lambda_request_usd": str(_quantize(lambda_request_usd)),
        "sfn_transitions_usd": str(_quantize(sfn_usd)),
    }
    return total_usd, usage_dict, rate_card


def compute_local_render_cost(
    duration_ms: int,
    rates: CostRateCard,
    *,
    chunks: int = 1,
) -> tuple[Decimal, dict[str, object], dict[str, object]]:
    clamped_ms = max(0, int(duration_ms))
    hours = Decimal(clamped_ms) / Decimal(3_600_000)
    total_usd = _quantize(hours * rates.local_render_hour_usd)
    usage_dict: dict[str, object] = {
        "wall_duration_ms": clamped_ms,
        "chunks": max(1, int(chunks)),
    }
    rate_card: dict[str, object] = {
        "local_render_hour_usd": str(rates.local_render_hour_usd),
    }
    return total_usd, usage_dict, rate_card


def compute_cache_hit_render_cost() -> tuple[Decimal, dict[str, object], dict[str, object]]:
    return _ZERO, {"cache_hit": True}, {}


def compute_weather_sync_cost(
    *,
    days_fetched: int,
    cache_hits: int,
    rates: CostRateCard,
) -> tuple[Decimal, dict[str, object], dict[str, object]]:
    fetched = max(0, int(days_fetched))
    hits = max(0, int(cache_hits))
    records_billed = fetched * _RECORDS_PER_WEATHER_DAY
    total_usd = _quantize(Decimal(records_billed) * rates.weather_record_usd)
    usage_dict: dict[str, object] = {
        "days_fetched": fetched,
        "records_billed": records_billed,
        "cache_hits": hits,
    }
    rate_card: dict[str, object] = {
        "weather_record_usd": str(rates.weather_record_usd),
        "records_per_day": _RECORDS_PER_WEATHER_DAY,
    }
    return total_usd, usage_dict, rate_card


def record_usage_cost_event(
    db: Session,
    *,
    cost_category: CostCategory,
    project_id: uuid.UUID,
    source_job_id: uuid.UUID,
    backend_or_provider: str,
    terminal_status: CostTerminalStatus,
    cost_usd: Decimal,
    usage_json: dict[str, object],
    rate_card_json: dict[str, object],
    credits_charged: int = 0,
    duration_ms: int | None = None,
    is_cache_hit: bool = False,
    occurred_at: datetime | None = None,
    operational_service: str = "api",
) -> bool:
    try:
        event_id = uuid.uuid4()
        idem_key = f"{cost_category}:{source_job_id}"
        ts = occurred_at if occurred_at is not None else datetime.now(UTC)
        quantized_cost = _quantize(cost_usd)
        credits = max(0, int(credits_charged))
        values: dict[str, object] = {
            "id": event_id,
            "occurred_at": ts,
            "cost_category": cost_category,
            "project_id": project_id,
            "source_job_id": source_job_id,
            "idempotency_key": idem_key,
            "backend_or_provider": backend_or_provider,
            "terminal_status": terminal_status,
            "is_cache_hit": is_cache_hit,
            "credits_charged": credits,
            "duration_ms": int(duration_ms) if duration_ms is not None else None,
            "cost_usd": quantized_cost,
            "usage_json": usage_json,
            "rate_card_json": rate_card_json,
        }
        bind = db.get_bind()
        with db.begin_nested():
            if bind.dialect.name == "postgresql":
                result = db.execute(
                    postgresql.insert(_COST_TABLE)
                    .values(values)
                    .on_conflict_do_nothing(index_elements=["idempotency_key"])
                )
            else:
                result = db.execute(
                    sqlite.insert(_COST_TABLE)
                    .values(values)
                    .on_conflict_do_nothing(index_elements=["idempotency_key"])
                )
    except Exception:
        logger.warning("usage cost recording failed", exc_info=True)
        return False

    inserted = int(getattr(result, "rowcount", 0) or 0) > 0
    if inserted:
        payload: _PendingCostEvent = {
            "service": operational_service,
            "category": cost_category,
            "project_id": project_id,
            "source_job_id": source_job_id,
            "backend_or_provider": backend_or_provider,
            "status": terminal_status,
            "cost_usd": str(quantized_cost),
            "credits_charged": credits,
            "is_cache_hit": is_cache_hit,
        }
        if db.in_transaction():
            pending = cast(
                list[_PendingCostEvent],
                db.info.setdefault(_PENDING_COST_EVENTS_KEY, []),
            )
            pending.append(payload)
        else:
            try:
                record_cost_event(**payload)
            except Exception:
                logger.warning("usage cost operational event emission failed", exc_info=True)
    return inserted


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def build_cost_metrics_lines(db: Session) -> list[str]:
    rows = db.execute(
        select(
            UsageCostEvent.cost_category,
            UsageCostEvent.backend_or_provider,
            UsageCostEvent.terminal_status,
            func.count(),
            func.coalesce(func.sum(UsageCostEvent.cost_usd), 0),
            func.coalesce(func.sum(UsageCostEvent.credits_charged), 0),
        ).group_by(
            UsageCostEvent.cost_category,
            UsageCostEvent.backend_or_provider,
            UsageCostEvent.terminal_status,
        )
    ).all()

    if db.get_bind().dialect.name == "postgresql":
        pg_billed = UsageCostEvent.usage_json.op("->>")("records_billed")
        pg_hits = UsageCostEvent.usage_json.op("->>")("cache_hits")
        billed_expr = case(
            (pg_billed.op("~")(r"^[0-9]+$"), sa_cast(pg_billed, BigInteger)),
            else_=0,
        )
        hits_expr = case(
            (pg_hits.op("~")(r"^[0-9]+$"), sa_cast(pg_hits, BigInteger)),
            else_=0,
        )
    else:
        sqlite_billed = func.json_extract(UsageCostEvent.usage_json, "$.records_billed")
        sqlite_hits = func.json_extract(UsageCostEvent.usage_json, "$.cache_hits")
        billed_expr = case(
            (
                and_(
                    func.json_type(UsageCostEvent.usage_json, "$.records_billed") == "integer",
                    sa_cast(sqlite_billed, BigInteger) > 0,
                ),
                sa_cast(sqlite_billed, BigInteger),
            ),
            else_=0,
        )
        hits_expr = case(
            (
                and_(
                    func.json_type(UsageCostEvent.usage_json, "$.cache_hits") == "integer",
                    sa_cast(sqlite_hits, BigInteger) > 0,
                ),
                sa_cast(sqlite_hits, BigInteger),
            ),
            else_=0,
        )

    billed_sum, hits_sum = db.execute(
        select(
            func.coalesce(func.sum(billed_expr), 0),
            func.coalesce(func.sum(hits_expr), 0),
        ).where(UsageCostEvent.cost_category == "weather_sync")
    ).one()
    weather_records_billed = int(billed_sum or 0)
    weather_cache_hits = int(hits_sum or 0)

    lines = [
        "# HELP trip_usage_cost_usd_total Cumulative recorded variable cost in USD.",
        "# TYPE trip_usage_cost_usd_total counter",
    ]
    event_lines = [
        "# HELP trip_usage_cost_events_total Cumulative count of recorded cost events.",
        "# TYPE trip_usage_cost_events_total counter",
    ]
    credits_lines = [
        "# HELP trip_usage_cost_credits_charged_total "
        "Cumulative net credits charged across recorded cost events.",
        "# TYPE trip_usage_cost_credits_charged_total counter",
    ]
    for category, backend, status_val, count_val, cost_sum, credits_sum in rows:
        labels = (
            f'category="{_escape_label(str(category))}",'
            f'backend="{_escape_label(str(backend))}",'
            f'status="{_escape_label(str(status_val))}"'
        )
        lines.append(f"trip_usage_cost_usd_total{{{labels}}} {Decimal(str(cost_sum)):.6f}")
        event_lines.append(f"trip_usage_cost_events_total{{{labels}}} {int(count_val)}")
        credits_lines.append(
            f"trip_usage_cost_credits_charged_total{{{labels}}} {int(credits_sum)}"
        )

    lines.extend(event_lines)
    lines.extend(credits_lines)
    lines.extend(
        [
            "# HELP trip_weather_records_billed_total "
            "Cumulative Visual Crossing weather records billed.",
            "# TYPE trip_weather_records_billed_total counter",
            f"trip_weather_records_billed_total {weather_records_billed}",
            "# HELP trip_weather_cache_hits_total "
            "Cumulative weather hourly samples served from cache.",
            "# TYPE trip_weather_cache_hits_total counter",
            f"trip_weather_cache_hits_total {weather_cache_hits}",
        ]
    )
    return lines
