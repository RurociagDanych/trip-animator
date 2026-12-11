from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _deploy_script() -> str:
    return (REPO_ROOT / ".github" / "workflows" / "deploy-vps.yml").read_text(encoding="utf-8")


def test_the_deploy_unpauses_the_gold_dag_after_the_health_check_and_before_the_prune() -> None:
    script = _deploy_script()
    health = script.index('fail_deploy "Health check failed after 30 attempts')
    unpause = script.index("==> Unpausing trip_dbt_gold_pipeline")
    prune = script.index('if [[ "$PRUNE_BUILDER_CACHE" == "true" ]]')
    assert health < unpause < prune


def test_the_unpause_retries_and_never_fails_the_deploy() -> None:
    script = _deploy_script()
    start = script.index("==> Unpausing trip_dbt_gold_pipeline")
    block = script[start : script.index('if [[ "$PRUNE_BUILDER_CACHE"', start)]
    assert "seq 1 10" in block
    assert "exec -T airflow airflow dags unpause trip_dbt_gold_pipeline" in block
    assert "sleep 6" in block
    assert "Warning: could not unpause trip_dbt_gold_pipeline" in block
    assert "fail_deploy" not in block
    assert "exit 1" not in block
