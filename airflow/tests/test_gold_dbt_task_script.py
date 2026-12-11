from __future__ import annotations

import contextlib
import re
import sys
import types
import uuid
from pathlib import Path
from typing import Any

import pytest

MAIN_TF = (
    Path(__file__).resolve().parents[2] / "infra" / "terraform" / "modules" / "compute" / "main.tf"
).read_text(encoding="utf-8")


def _task_script() -> str:
    marker = "from trip_airflow import build_user_gold"
    start = MAIN_TF.index(marker)
    block_start = MAIN_TF.rindex("join(", 0, start)
    block_end = MAIN_TF.index("]),", start)
    lines = re.findall(r'^\s*"((?:[^"\\]|\\.)*)",$', MAIN_TF[block_start:block_end], re.M)
    return "\n".join(line.encode().decode("unicode_escape") for line in lines)


def _run_script(
    monkeypatch: pytest.MonkeyPatch, user_ids: list[uuid.UUID], failing: set[uuid.UUID]
) -> tuple[int, list[str]]:
    calls: list[str] = []

    def build_user_gold(rt: Any, user_id: uuid.UUID) -> dict[str, str]:
        if user_id in failing:
            raise RuntimeError("boom")
        return {"status": "success"}

    def remove_legacy_shared_gold(store: Any) -> dict[str, bool]:
        calls.append("legacy")
        return {}

    class _Session(contextlib.AbstractContextManager[Any]):
        def __exit__(self, *_: Any) -> None:
            return None

        def __enter__(self) -> Any:
            return object()

    runtime = types.SimpleNamespace(session_factory=_Session, store=object())

    @contextlib.contextmanager
    def open_runtime() -> Any:
        yield runtime

    package = types.ModuleType("trip_airflow")
    package.build_user_gold = build_user_gold  # type: ignore[attr-defined]
    package.list_users_with_silver = lambda db: user_ids  # type: ignore[attr-defined]
    package.remove_legacy_shared_gold = remove_legacy_shared_gold  # type: ignore[attr-defined]
    runtime_module = types.ModuleType("trip_airflow.runtime")
    runtime_module.open_runtime = open_runtime  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "trip_airflow", package)
    monkeypatch.setitem(sys.modules, "trip_airflow.runtime", runtime_module)
    with pytest.raises(SystemExit) as exit_info:
        exec(compile(_task_script(), "dbt-task", "exec"), {"__name__": "__main__"})  # noqa: S102
    return int(exit_info.value.code or 0), calls


def test_the_task_removes_the_legacy_gold_when_there_are_no_users(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, calls = _run_script(monkeypatch, [], set())
    assert (code, calls) == (0, ["legacy"])


def test_the_task_removes_the_legacy_gold_when_every_user_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, calls = _run_script(monkeypatch, [uuid.uuid4(), uuid.uuid4()], set())
    assert (code, calls) == (0, ["legacy"])


def test_the_task_keeps_the_legacy_gold_when_any_user_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = uuid.uuid4()
    code, calls = _run_script(monkeypatch, [uuid.uuid4(), bad], {bad})
    assert (code, calls) == (1, [])
