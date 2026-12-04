from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from botocore.exceptions import ClientError
from conftest import SAMPLE_GPX, HarnessFactory
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from trip_api.costs import (
    CostRateCard,
    RemoteExecutionUsage,
    _quantize,
    build_cost_metrics_lines,
    compute_aws_sfn_lambda_cost,
    compute_cache_hit_render_cost,
    compute_local_render_cost,
    compute_weather_sync_cost,
    record_usage_cost_event,
)
from trip_api.db import Project, RenderJob, UsageCostEvent, User, create_db_engine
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
    assert usage is not None
    assert usage.sfn_state_transitions == 3
    assert usage.lambda_invocations == 3
    assert usage.retries == 1
    assert usage.lambda_billed_ms == 18_000
    assert usage.lambda_memory_mb == 10240


def test_parse_sfn_execution_history_empty_and_inflight_observed_at() -> None:
    assert parse_sfn_execution_history([], default_lambda_memory_mb=10240) is None

    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    events: list[dict[str, Any]] = [
        {"id": 1, "type": "ExecutionStarted", "timestamp": t0},
        {"id": 2, "type": "TaskStateEntered", "timestamp": t0 + timedelta(seconds=1)},
        {"id": 3, "type": "TaskStarted", "timestamp": t0 + timedelta(seconds=2)},
    ]
    usage = parse_sfn_execution_history(
        events,
        default_lambda_memory_mb=10240,
        observed_at=t0 + timedelta(seconds=17),
    )
    assert usage is not None
    assert usage.lambda_invocations == 1
    assert usage.lambda_billed_ms == 15_000
    assert usage.sfn_state_transitions == 1


def test_aws_backend_get_execution_usage_breaks_on_repeated_next_token() -> None:
    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)

    class _LoopingSfn:
        def __init__(self) -> None:
            self.calls = 0

        def get_execution_history(self, **kwargs: Any) -> dict[str, Any]:
            _ = kwargs
            self.calls += 1
            return {
                "events": [
                    {"id": 1, "type": "TaskStateEntered", "timestamp": t0},
                    {"id": 2, "type": "TaskStarted", "timestamp": t0},
                    {
                        "id": 3,
                        "previousEventId": 2,
                        "type": "TaskSucceeded",
                        "timestamp": t0 + timedelta(seconds=2),
                    },
                ],
                "nextToken": "same-token",
            }

    sfn = _LoopingSfn()
    backend = AwsSfnLambdaBackend(
        state_machine_arn="arn:aws:states:us-east-1:123456789012:stateMachine:render",
        staging_bucket="staging",
        region="us-east-1",
        s3_client=object(),
        sfn_client=sfn,
    )
    usage = backend.get_execution_usage("arn:aws:states:us-east-1:123456789012:execution:render:3")
    assert usage is not None
    assert sfn.calls == 2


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
    utc_trunc_sqls = [sql for sql in raw_sqls if "date_trunc('day'" in sql]
    assert len(utc_trunc_sqls) == 2
    assert all("date_trunc('day', occurred_at, 'UTC')" in sql for sql in utc_trunc_sqls)
    panel_8 = next(panel for panel in dashboard["panels"] if panel["id"] == 8)
    assert "(All Time)" in panel_8["title"]

    datasource_path = (
        repo_root / "infra/observability/grafana/provisioning/datasources/postgres-costs.yaml"
    )
    ds_text = datasource_path.read_text(encoding="utf-8")
    assert "uid: trip-postgres-costs" in ds_text
    assert "user: grafana_cost_ro" in ds_text
    assert "$__file{/run/secrets/grafana_pg_costs_password}" in ds_text


def test_alembic_0018_views_and_downgrade_roundtrip_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "alembic_0018.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", db_url)

    api_dir = Path(__file__).resolve().parents[1]
    cfg = AlembicConfig(str(api_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(api_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    alembic_command.upgrade(cfg, "head")
    engine = create_db_engine(db_url)
    try:
        proj_with_weather = uuid.uuid4().hex
        proj_without_weather = uuid.uuid4().hex
        r1 = uuid.uuid4().hex
        r2 = uuid.uuid4().hex
        r3 = uuid.uuid4().hex
        w1 = uuid.uuid4().hex
        w2 = uuid.uuid4().hex
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO usage_cost_events (
                        id, cost_category, project_id, source_job_id, idempotency_key,
                        backend_or_provider, terminal_status, is_cache_hit, credits_charged,
                        duration_ms, cost_usd, usage_json, rate_card_json
                    ) VALUES
                    (
                        :id1, 'render_compute', :p1, :r1, :k1, 'aws_sfn_lambda',
                        'succeeded', 0, 100, 30000, 0.020000, '{}', '{}'
                    ),
                    (
                        :id2, 'render_compute', :p1, :r2, :k2, 'cache_hit',
                        'succeeded', 1, 0, 0, 0.000000, '{}', '{}'
                    ),
                    (
                        :id3, 'weather_sync', :p1, :w1, :k3, 'visual_crossing',
                        'succeeded', 0, 0, 500, 0.002400, '{"records_billed": 24}', '{}'
                    ),
                    (
                        :id4, 'weather_sync', :p1, :w2, :k4, 'visual_crossing',
                        'failed', 0, 0, 400, 0.004800, '{"records_billed": 48}', '{}'
                    ),
                    (
                        :id5, 'render_compute', :p2, :r3, :k5, 'local',
                        'cancelled', 0, 50, 1000, 0.001000, '{}', '{}'
                    )
                    """
                ),
                {
                    "id1": uuid.uuid4().hex,
                    "id2": uuid.uuid4().hex,
                    "id3": uuid.uuid4().hex,
                    "id4": uuid.uuid4().hex,
                    "id5": uuid.uuid4().hex,
                    "p1": proj_with_weather,
                    "p2": proj_without_weather,
                    "r1": r1,
                    "r2": r2,
                    "r3": r3,
                    "w1": w1,
                    "w2": w2,
                    "k1": f"render_compute:{r1}",
                    "k2": f"render_compute:{r2}",
                    "k3": f"weather_sync:{w1}",
                    "k4": f"weather_sync:{w2}",
                    "k5": f"render_compute:{r3}",
                },
            )
            summary_rows = {
                row.project_id: row
                for row in conn.execute(text("SELECT * FROM v_project_cost_summary")).all()
            }
            p1_sum = summary_rows[proj_with_weather]
            assert p1_sum.render_count == 2
            assert p1_sum.render_succeeded_count == 2
            assert p1_sum.render_cache_hit_count == 1
            assert p1_sum.weather_sync_count == 2
            assert Decimal(str(p1_sum.render_compute_cost_usd)).quantize(
                Decimal("0.000001")
            ) == Decimal("0.020000")
            assert Decimal(str(p1_sum.weather_cost_usd)).quantize(Decimal("0.000001")) == Decimal(
                "0.007200"
            )
            assert Decimal(str(p1_sum.total_cost_usd)).quantize(Decimal("0.000001")) == Decimal(
                "0.027200"
            )
            assert p1_sum.total_credits_charged == 100

            p2_sum = summary_rows[proj_without_weather]
            assert p2_sum.render_count == 1
            assert p2_sum.render_cancelled_count == 1
            assert p2_sum.weather_sync_count == 0
            assert Decimal(str(p2_sum.weather_cost_usd)) == Decimal("0")

            joined_rows = {
                row.render_job_id: row
                for row in conn.execute(
                    text("SELECT * FROM v_render_cost_with_project_weather")
                ).all()
            }
            assert Decimal(str(joined_rows[r1].project_weather_cost_usd)).quantize(
                Decimal("0.000001")
            ) == Decimal("0.007200")
            assert Decimal(str(joined_rows[r1].render_plus_project_weather_usd)).quantize(
                Decimal("0.000001")
            ) == Decimal("0.027200")
            assert joined_rows[r3].project_weather_sync_count == 0
            assert Decimal(str(joined_rows[r3].project_weather_cost_usd)) == Decimal("0")
            assert Decimal(str(joined_rows[r3].render_plus_project_weather_usd)).quantize(
                Decimal("0.000001")
            ) == Decimal("0.001000")
    finally:
        engine.dispose()

    alembic_command.downgrade(cfg, "0017_backfill_stage_bboxes")
    engine_down = create_db_engine(db_url)
    try:
        insp = inspect(engine_down)
        assert "usage_cost_events" not in set(insp.get_table_names())
        assert "v_project_cost_summary" not in set(insp.get_view_names())
        assert "v_render_cost_with_project_weather" not in set(insp.get_view_names())
        ws_cols = {c["name"] for c in insp.get_columns("weather_sync_jobs")}
        assert "days_fetched" not in ws_cols
        assert "cache_hits" not in ws_cols
    finally:
        engine_down.dispose()

    alembic_command.upgrade(cfg, "head")
    engine_up = create_db_engine(db_url)
    try:
        insp_up = inspect(engine_up)
        assert "usage_cost_events" in set(insp_up.get_table_names())
        assert {"v_project_cost_summary", "v_render_cost_with_project_weather"} <= set(
            insp_up.get_view_names()
        )
    finally:
        engine_up.dispose()


def test_costs_quantize_edge_cases_and_negative_memory_fallback() -> None:
    assert _quantize(Decimal("NaN")) == Decimal("0.000000")
    assert _quantize(Decimal("Infinity")) == Decimal("0.000000")
    assert _quantize(Decimal("-Infinity")) == Decimal("0.000000")
    assert _quantize(Decimal("-5.25")) == Decimal("0.000000")
    assert _quantize(Decimal("5000000.1234567")) == Decimal("999999.999999")

    rates = CostRateCard(aws_lambda_default_memory_mb=10240)
    usage = RemoteExecutionUsage(
        lambda_invocations=1,
        lambda_billed_ms=1000,
        lambda_memory_mb=-512,
        sfn_state_transitions=1,
    )
    _, usage_dict, _ = compute_aws_sfn_lambda_cost(usage, rates)
    assert usage_dict["lambda_memory_mb"] == 10240


def test_record_usage_cost_event_savepoint_and_commit_deferred_emission(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = make_harness()
    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "trip_api.costs.record_cost_event",
        lambda **kwargs: emitted.append(kwargs),
    )

    with harness.session_factory() as db:
        user = User(email=f"sp-{uuid.uuid4().hex[:8]}@example.com", password_hash="x")
        db.add(user)
        db.flush()
        project = Project(owner_user_id=user.id, title="Savepoint Isolation")
        db.add(project)
        db.flush()

        failed_insert = record_usage_cost_event(
            db,
            cost_category="invalid_category",  # type: ignore[arg-type]
            project_id=project.id,
            source_job_id=uuid.uuid4(),
            backend_or_provider="local",
            terminal_status="succeeded",
            cost_usd=Decimal("0.01"),
            usage_json={},
            rate_card_json={},
        )
        assert failed_insert is False
        db.commit()
        project_id = project.id

    with harness.session_factory() as db:
        assert db.get(Project, project_id) is not None
        assert emitted == []

        rolled_job = uuid.uuid4()
        ok_before_rollback = record_usage_cost_event(
            db,
            cost_category="render_compute",
            project_id=project_id,
            source_job_id=rolled_job,
            backend_or_provider="local",
            terminal_status="succeeded",
            cost_usd=Decimal("0.01"),
            usage_json={},
            rate_card_json={},
        )
        assert ok_before_rollback is True
        assert emitted == []
        db.rollback()
        assert emitted == []

        committed_job = uuid.uuid4()
        ok_before_commit = record_usage_cost_event(
            db,
            cost_category="render_compute",
            project_id=project_id,
            source_job_id=committed_job,
            backend_or_provider="local",
            terminal_status="succeeded",
            cost_usd=Decimal("0.02"),
            usage_json={},
            rate_card_json={},
        )
        assert ok_before_commit is True
        assert emitted == []
        db.commit()
        assert len(emitted) == 1
        assert emitted[0]["source_job_id"] == committed_job


def test_metrics_endpoint_populated_and_degrades_gracefully_on_cost_error(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = make_harness()
    with harness.session_factory() as db:
        pid = uuid.uuid4()
        record_usage_cost_event(
            db,
            cost_category="render_compute",
            project_id=pid,
            source_job_id=uuid.uuid4(),
            backend_or_provider="aws_sfn_lambda",
            terminal_status="succeeded",
            cost_usd=Decimal("0.032500"),
            usage_json={},
            rate_card_json={},
            credits_charged=120,
        )
        record_usage_cost_event(
            db,
            cost_category="weather_sync",
            project_id=pid,
            source_job_id=uuid.uuid4(),
            backend_or_provider="visual_crossing",
            terminal_status="succeeded",
            cost_usd=Decimal("0.002400"),
            usage_json={"records_billed": 24, "cache_hits": 7},
            rate_card_json={},
        )
        record_usage_cost_event(
            db,
            cost_category="weather_sync",
            project_id=pid,
            source_job_id=uuid.uuid4(),
            backend_or_provider="visual_crossing",
            terminal_status="failed",
            cost_usd=Decimal("0.000000"),
            usage_json={"records_billed": "bad", "cache_hits": -5},
            rate_card_json={},
        )
        db.commit()

    client = TestClient(harness.app)
    resp = client.get("/metrics")
    assert resp.status_code == 200
    body = resp.text
    assert (
        'trip_usage_cost_usd_total{category="render_compute",'
        'backend="aws_sfn_lambda",status="succeeded"} 0.032500'
    ) in body
    assert (
        'trip_usage_cost_credits_charged_total{category="render_compute",'
        'backend="aws_sfn_lambda",status="succeeded"} 120'
    ) in body
    assert "trip_weather_records_billed_total 24" in body
    assert "trip_weather_cache_hits_total 7" in body

    def _boom(_db: Any) -> list[str]:
        raise RuntimeError("cost view unavailable")

    monkeypatch.setattr("trip_api.main.build_cost_metrics_lines", _boom)
    degraded = client.get("/metrics")
    assert degraded.status_code == 200
    assert "trip_db_up 1" in degraded.text
    assert "trip_usage_cost_usd_total" not in degraded.text


def test_render_router_cache_hit_and_cancel_cost_events(
    make_harness: HarnessFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = make_harness()
    email = f"router-cost-{uuid.uuid4().hex[:8]}@example.com"
    harness.create_user(email)
    client, csrf = harness.login_client(email)
    headers = {"X-CSRF-Token": csrf}

    proj_resp = client.post(
        "/api/v1/projects",
        json={"title": "Router Cost Trip"},
        headers=headers,
    )
    assert proj_resp.status_code == 201
    project_id = proj_resp.json()["id"]

    gpx_resp = client.post(
        f"/api/v1/projects/{project_id}/gpx",
        files={"file": ("day1.gpx", SAMPLE_GPX, "application/gpx+xml")},
        data={"name": "Day 1", "day_index": "1"},
        headers=headers,
    )
    assert gpx_resp.status_code == 201

    first_resp = client.post(
        f"/api/v1/projects/{project_id}/renders",
        json={"resolution": "1280x720", "fps": 30, "duration_seconds": 10.0},
        headers={**headers, "Idempotency-Key": "cache-seed-1"},
    )
    assert first_resp.status_code == 202, first_resp.text
    first_job_id = uuid.UUID(first_resp.json()["id"])

    output_key = f"outputs/{first_job_id}.mp4"
    harness.store.put_bytes(output_key, b"fake-mp4", content_type="video/mp4")
    with harness.session_factory() as db:
        first_job = db.get(RenderJob, first_job_id)
        assert first_job is not None
        first_job.status = "succeeded"
        first_job.output_object_key = output_key
        first_job.expires_at = datetime.now(UTC) + timedelta(days=7)
        db.commit()

    cached_resp = client.post(
        f"/api/v1/projects/{project_id}/renders",
        json={"resolution": "1280x720", "fps": 30, "duration_seconds": 10.0},
        headers={**headers, "Idempotency-Key": "cache-hit-2"},
    )
    assert cached_resp.status_code == 202, cached_resp.text
    cached_job_id = uuid.UUID(cached_resp.json()["id"])

    with harness.session_factory() as db:
        cached_cost = db.scalar(
            select(UsageCostEvent).where(UsageCostEvent.source_job_id == cached_job_id)
        )
        assert cached_cost is not None
        assert cached_cost.backend_or_provider == "cache_hit"
        assert cached_cost.is_cache_hit is True
        assert cached_cost.cost_usd == Decimal("0.000000")
        assert cached_cost.credits_charged == 0
        assert cached_cost.duration_ms == 0

    queued_resp = client.post(
        f"/api/v1/projects/{project_id}/renders",
        json={"resolution": "1920x1080", "fps": 30, "duration_seconds": 10.0},
        headers={**headers, "Idempotency-Key": "cancel-queued-1"},
    )
    assert queued_resp.status_code == 202, queued_resp.text
    queued_job_id = uuid.UUID(queued_resp.json()["id"])

    cancel_queued = client.post(f"/api/v1/renders/{queued_job_id}/cancel", headers=headers)
    assert cancel_queued.status_code == 200
    assert cancel_queued.json()["status"] == "cancelled"

    with harness.session_factory() as db:
        queued_cost = db.scalar(
            select(UsageCostEvent).where(UsageCostEvent.source_job_id == queued_job_id)
        )
        assert queued_cost is not None
        assert queued_cost.terminal_status == "cancelled"
        assert queued_cost.cost_usd == Decimal("0.000000")
        assert queued_cost.credits_charged == 0

    running_resp = client.post(
        f"/api/v1/projects/{project_id}/renders",
        json={"resolution": "1920x1080", "fps": 30, "duration_seconds": 12.0},
        headers={**headers, "Idempotency-Key": "cancel-running-1"},
    )
    assert running_resp.status_code == 202, running_resp.text
    running_job_id = uuid.UUID(running_resp.json()["id"])

    with harness.session_factory() as db:
        running_job = db.get(RenderJob, running_job_id)
        assert running_job is not None
        running_job.status = "running"
        db.commit()

    cancel_running = client.post(f"/api/v1/renders/{running_job_id}/cancel", headers=headers)
    assert cancel_running.status_code == 200
    assert cancel_running.json()["status"] == "cancelled"

    with harness.session_factory() as db:
        premature_cost = db.scalar(
            select(UsageCostEvent).where(UsageCostEvent.source_job_id == running_job_id)
        )
        assert premature_cost is None

    remote_job_id = uuid.uuid4()
    with harness.session_factory() as db:
        user_row = db.scalar(select(User).where(User.email == email))
        assert user_row is not None
        db.add(
            RenderJob(
                id=remote_job_id,
                project_id=uuid.UUID(project_id),
                owner_user_id=user_row.id,
                idempotency_key="cancel-remote-fail-cost",
                idempotency_hash="rh1",
                spec_json={},
                status="running",
                render_backend="aws_sfn_lambda",
                external_execution_id="arn:aws:states:us-east-1:1:execution:r:cancel-fail",
                remote_dispatched_at=datetime.now(UTC),
                credits_charged=50,
            )
        )
        db.commit()

    class _CancelBackend:
        name = "aws_sfn_lambda"
        is_remote = True

        def cancel(self, execution_ref: str) -> None:
            _ = execution_ref

        def get_execution_usage(self, execution_ref: str) -> RemoteExecutionUsage:
            _ = execution_ref
            return RemoteExecutionUsage(
                lambda_invocations=1,
                lambda_billed_ms=5000,
                lambda_memory_mb=10240,
                sfn_state_transitions=2,
            )

    harness.app.state.render_backend = _CancelBackend()

    def _fail_record(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("db write failed")

    monkeypatch.setattr("trip_api.routers.renders.record_usage_cost_event", _fail_record)
    cancel_remote = client.post(f"/api/v1/renders/{remote_job_id}/cancel", headers=headers)
    assert cancel_remote.status_code == 200
    assert cancel_remote.json()["status"] == "cancelled"
