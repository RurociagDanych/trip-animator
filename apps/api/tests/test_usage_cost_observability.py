from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError
from conftest import HarnessFactory
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from trip_api.costs import (
    CostRateCard,
    RemoteExecutionUsage,
    build_cost_metrics_lines,
    compute_aws_sfn_lambda_cost,
    compute_cache_hit_render_cost,
    compute_local_render_cost,
    compute_weather_sync_cost,
    record_usage_cost_event,
)
from trip_api.db import Project, RenderJob, UsageCostEvent, User
from trip_api.remote_renders import _mark_remote_cancelled, _mark_remote_failed
from trip_api.render_backends import AwsSfnLambdaBackend, parse_sfn_execution_history


def test_pricing_calculators() -> None:
    rates = CostRateCard(
        aws_lambda_gb_second_usd=Decimal("0.0000166667"),
        aws_lambda_request_usd=Decimal("0.0000002"),
        aws_sfn_transition_usd=Decimal("0.000025"),
        aws_lambda_default_memory_mb=10240,
        local_render_hour_usd=Decimal("0.10"),
        weather_record_usd=Decimal("0.0001"),
    )

    usage = RemoteExecutionUsage(
        lambda_invocations=4,
        lambda_billed_ms=60_000,
        lambda_memory_mb=10240,
        sfn_state_transitions=12,
        retries=1,
    )
    aws_cost, aws_usage, aws_rates = compute_aws_sfn_lambda_cost(usage, rates)
    assert aws_cost == Decimal("0.010301")
    assert aws_usage["lambda_invocations"] == 4
    assert aws_usage["lambda_billed_ms"] == 60_000
    assert aws_usage["sfn_state_transitions"] == 12
    assert aws_usage["retries"] == 1
    assert aws_rates["aws_lambda_default_memory_mb"] == 10240

    fallback_cost, fallback_usage, _ = compute_aws_sfn_lambda_cost(None, rates)
    assert fallback_cost == Decimal("0.000000")
    assert fallback_usage["telemetry_source"] == "fallback_none"

    local_cost, local_usage, _ = compute_local_render_cost(360_000, rates, chunks=2)
    assert local_cost == Decimal("0.010000")
    assert local_usage["wall_duration_ms"] == 360_000
    assert local_usage["chunks"] == 2

    cache_cost, cache_usage, _ = compute_cache_hit_render_cost()
    assert cache_cost == Decimal("0.000000")
    assert cache_usage == {"cache_hit": True}

    weather_cost, weather_usage, _ = compute_weather_sync_cost(
        days_fetched=3, cache_hits=5, rates=rates
    )
    assert weather_cost == Decimal("0.007200")
    assert weather_usage == {"days_fetched": 3, "records_billed": 72, "cache_hits": 5}


def test_parse_sfn_execution_history_with_retries_and_abort() -> None:
    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    events: list[dict[str, Any]] = [
        {"id": 1, "type": "ExecutionStarted", "timestamp": t0},
        {"id": 2, "type": "TaskStateEntered", "timestamp": t0 + timedelta(seconds=1)},
        {"id": 3, "type": "LambdaFunctionScheduled", "timestamp": t0 + timedelta(seconds=1)},
        {
            "id": 4,
            "previousEventId": 3,
            "type": "LambdaFunctionStarted",
            "timestamp": t0 + timedelta(seconds=2),
        },
        {
            "id": 5,
            "previousEventId": 4,
            "type": "LambdaFunctionFailed",
            "timestamp": t0 + timedelta(seconds=7),
        },
        {"id": 6, "type": "TaskStateEntered", "timestamp": t0 + timedelta(seconds=8)},
        {"id": 7, "type": "LambdaFunctionScheduled", "timestamp": t0 + timedelta(seconds=8)},
        {
            "id": 8,
            "previousEventId": 7,
            "type": "LambdaFunctionStarted",
            "timestamp": t0 + timedelta(seconds=9),
        },
        {
            "id": 9,
            "previousEventId": 8,
            "type": "LambdaFunctionSucceeded",
            "timestamp": t0 + timedelta(seconds=19),
        },
        {"id": 10, "type": "TaskStateEntered", "timestamp": t0 + timedelta(seconds=20)},
        {
            "id": 11,
            "previousEventId": 10,
            "type": "LambdaFunctionStarted",
            "timestamp": t0 + timedelta(seconds=21),
        },
        {"id": 12, "type": "ExecutionAborted", "timestamp": t0 + timedelta(seconds=24)},
    ]

    usage = parse_sfn_execution_history(events, default_lambda_memory_mb=10240)
    assert usage.sfn_state_transitions == 3
    assert usage.lambda_invocations == 3
    assert usage.retries == 1
    assert usage.lambda_billed_ms == 18_000
    assert usage.lambda_memory_mb == 10240


def test_aws_backend_get_execution_usage_paginates_and_handles_access_denied() -> None:
    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)

    class _PaginatingSfn:
        def __init__(self) -> None:
            self.calls = 0

        def get_execution_history(self, **kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            if "nextToken" not in kwargs:
                return {
                    "events": [
                        {"id": 1, "type": "TaskStateEntered", "timestamp": t0},
                        {"id": 2, "type": "LambdaFunctionStarted", "timestamp": t0},
                    ],
                    "nextToken": "page-2",
                }
            return {
                "events": [
                    {
                        "id": 3,
                        "previousEventId": 2,
                        "type": "LambdaFunctionSucceeded",
                        "timestamp": t0 + timedelta(seconds=4),
                    }
                ]
            }

    backend = AwsSfnLambdaBackend(
        state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:render",
        staging_bucket="staging",
        region="us-east-1",
        default_lambda_memory_mb=10240,
        s3_client=object(),
        sfn_client=_PaginatingSfn(),
    )
    usage = backend.get_execution_usage("arn:aws:states:us-east-1:123456789012:execution:render:1")
    assert usage is not None
    assert usage.lambda_invocations == 1
    assert usage.lambda_billed_ms == 4000
    assert usage.sfn_state_transitions == 1

    class _DeniedSfn:
        def get_execution_history(self, **kwargs: Any) -> dict[str, Any]:
            _ = kwargs
            raise ClientError(
                {"Error": {"Code": "AccessDeniedException", "Message": "denied"}},
                "GetExecutionHistory",
            )

    denied_backend = AwsSfnLambdaBackend(
        state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:render",
        staging_bucket="staging",
        region="us-east-1",
        s3_client=object(),
        sfn_client=_DeniedSfn(),
    )
    assert (
        denied_backend.get_execution_usage("arn:aws:states:us-east-1:123456789012:execution:r:2")
        is None
    )


def test_usage_cost_events_idempotent_survive_project_delete_and_join_views(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness()
    with harness.session_factory() as db_session:
        user = User(email=f"cost-{uuid.uuid4().hex[:8]}@example.com", password_hash="x")
        db_session.add(user)
        db_session.flush()
        project = Project(owner_user_id=user.id, title="Alps Cost Test")
        db_session.add(project)
        db_session.commit()
        project_id = project.id

        render_job_id = uuid.uuid4()
        weather_job_id = uuid.uuid4()

        inserted_1 = record_usage_cost_event(
            db_session,
            cost_category="render_compute",
            project_id=project_id,
            source_job_id=render_job_id,
            backend_or_provider="aws_sfn_lambda",
            terminal_status="succeeded",
            cost_usd=Decimal("0.015000"),
            usage_json={"lambda_billed_ms": 45000},
            rate_card_json={"aws_lambda_gb_second_usd": "0.0000166667"},
            credits_charged=100,
            duration_ms=45000,
        )
        inserted_dup = record_usage_cost_event(
            db_session,
            cost_category="render_compute",
            project_id=project_id,
            source_job_id=render_job_id,
            backend_or_provider="aws_sfn_lambda",
            terminal_status="succeeded",
            cost_usd=Decimal("0.099000"),
            usage_json={},
            rate_card_json={},
            credits_charged=999,
        )
        inserted_weather = record_usage_cost_event(
            db_session,
            cost_category="weather_sync",
            project_id=project_id,
            source_job_id=weather_job_id,
            backend_or_provider="visual_crossing",
            terminal_status="succeeded",
            cost_usd=Decimal("0.004800"),
            usage_json={"days_fetched": 2, "records_billed": 48, "cache_hits": 3},
            rate_card_json={"weather_record_usd": "0.0001"},
            duration_ms=850,
        )
        db_session.commit()

        assert inserted_1 is True
        assert inserted_dup is False
        assert inserted_weather is True

        db_session.delete(project)
        db_session.commit()

        events = list(
            db_session.scalars(
                select(UsageCostEvent).where(UsageCostEvent.project_id == project_id)
            ).all()
        )
        assert len(events) == 2

        lines = "\n".join(build_cost_metrics_lines(db_session))
        render_metric = (
            'trip_usage_cost_usd_total{category="render_compute",'
            'backend="aws_sfn_lambda",status="succeeded"} 0.015000'
        )
        weather_metric = (
            'trip_usage_cost_usd_total{category="weather_sync",'
            'backend="visual_crossing",status="succeeded"} 0.004800'
        )
        assert render_metric in lines
        assert weather_metric in lines
        assert "trip_weather_records_billed_total 48" in lines
        assert "trip_weather_cache_hits_total 3" in lines

        pid_param = project_id.hex if db_session.get_bind().dialect.name == "sqlite" else project_id
        row = db_session.execute(
            text(
                """
                SELECT
                    r.source_job_id,
                    r.cost_usd,
                    COALESCE(SUM(w.cost_usd), 0) AS weather_cost
                FROM usage_cost_events r
                LEFT JOIN usage_cost_events w
                  ON w.project_id = r.project_id AND w.cost_category = 'weather_sync'
                WHERE r.cost_category = 'render_compute' AND r.project_id = :pid
                GROUP BY r.source_job_id, r.cost_usd
                """
            ),
            {"pid": pid_param},
        ).one()
        assert Decimal(str(row[1])) == Decimal("0.015000")
        assert Decimal(str(row[2])) == Decimal("0.004800")


def test_remote_failed_and_cancelled_record_costs(
    make_harness: HarnessFactory,
) -> None:
    harness = make_harness()
    session_factory = harness.session_factory
    test_settings = harness.settings

    class _FakeRemoteBackend:
        name = "aws_sfn_lambda"
        is_remote = True

        def __init__(self, usage: RemoteExecutionUsage) -> None:
            self._usage = usage

        def submit(self, request: Any) -> Any:
            raise NotImplementedError

        def get_status(self, execution_ref: str) -> Any:
            raise NotImplementedError

        def get_execution_usage(self, execution_ref: str) -> RemoteExecutionUsage:
            _ = execution_ref
            return self._usage

        def cancel(self, execution_ref: str) -> None:
            _ = execution_ref

        def download_output(self, execution_ref: str, key: str, dest: Path) -> None:
            raise NotImplementedError

        def cleanup_staging(self, job_id: uuid.UUID) -> None:
            _ = job_id

    with session_factory() as db:
        user = User(email=f"remote-cost-{uuid.uuid4().hex[:8]}@example.com", password_hash="x")
        db.add(user)
        db.flush()
        project = Project(owner_user_id=user.id, title="Remote Cost Project")
        db.add(project)
        db.flush()
        failed_job = RenderJob(
            project_id=project.id,
            owner_user_id=user.id,
            idempotency_key="failed-1",
            idempotency_hash="h1",
            spec_json={},
            status="running",
            render_backend="aws_sfn_lambda",
            external_execution_id="arn:aws:states:us-east-1:1:execution:r:fail",
            remote_dispatched_at=datetime.now(UTC),
            credits_charged=100,
        )
        cancelled_job = RenderJob(
            project_id=project.id,
            owner_user_id=user.id,
            idempotency_key="cancelled-1",
            idempotency_hash="h2",
            spec_json={},
            status="running",
            render_backend="aws_sfn_lambda",
            external_execution_id="arn:aws:states:us-east-1:1:execution:r:cancel",
            remote_dispatched_at=datetime.now(UTC),
            credits_charged=80,
        )
        db.add_all([failed_job, cancelled_job])
        db.commit()
        failed_id = failed_job.id
        cancelled_id = cancelled_job.id

    fake_backend = _FakeRemoteBackend(
        RemoteExecutionUsage(
            lambda_invocations=2,
            lambda_billed_ms=30_000,
            lambda_memory_mb=10240,
            sfn_state_transitions=6,
            retries=1,
        )
    )
    assert (
        _mark_remote_failed(
            session_factory,
            test_settings,
            fake_backend,
            job_id=failed_id,
            error_message="boom",
        )
        == "failed"
    )
    assert (
        _mark_remote_cancelled(
            session_factory,
            test_settings,
            fake_backend,
            job_id=cancelled_id,
        )
        == "cancelled"
    )

    with session_factory() as db:
        failed_cost = db.scalar(
            select(UsageCostEvent).where(UsageCostEvent.source_job_id == failed_id)
        )
        cancelled_cost = db.scalar(
            select(UsageCostEvent).where(UsageCostEvent.source_job_id == cancelled_id)
        )
        assert failed_cost is not None
        assert failed_cost.terminal_status == "failed"
        assert failed_cost.credits_charged == 0
        assert failed_cost.cost_usd > Decimal("0")
        assert cancelled_cost is not None
        assert cancelled_cost.terminal_status == "cancelled"
        assert cancelled_cost.credits_charged == 80
        assert cancelled_cost.cost_usd > Decimal("0")


def test_metrics_endpoint_includes_cost_metrics(make_harness: HarnessFactory) -> None:
    harness = make_harness()
    client = TestClient(harness.app)
    resp = client.get("/metrics")
    assert resp.status_code == 200
    body = resp.text
    assert "trip_usage_cost_usd_total" in body
    assert "trip_usage_cost_events_total" in body
    assert "trip_weather_records_billed_total" in body
    assert "trip_weather_cache_hits_total" in body


def test_grafana_cost_dashboard_and_datasource_valid() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    dashboard_path = repo_root / "infra/observability/grafana/dashboards/costs.json"
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
    assert dashboard["uid"] == "trip-costs-overview"
    assert len(dashboard["panels"]) >= 8
    raw_sqls = [
        target.get("rawSql", "")
        for panel in dashboard["panels"]
        for target in panel.get("targets", [])
    ]
    assert any("v_render_cost_with_project_weather" in sql for sql in raw_sqls)
    assert any("v_project_cost_summary" in sql for sql in raw_sqls)

    datasource_path = (
        repo_root / "infra/observability/grafana/provisioning/datasources/postgres-costs.yaml"
    )
    ds_text = datasource_path.read_text(encoding="utf-8")
    assert "uid: trip-postgres-costs" in ds_text
    assert "user: grafana_cost_ro" in ds_text
