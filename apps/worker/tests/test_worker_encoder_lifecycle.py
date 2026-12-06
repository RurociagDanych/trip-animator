from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from trip_worker.encoder import EncoderError, StreamingVideoEncoder

SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]
STDIN_IGNORER_SIGTERM_PROOF = [
    sys.executable,
    "-c",
    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)",
]


def _encoder(tmp_path: Path, args: list[str]) -> StreamingVideoEncoder:
    encoder = StreamingVideoEncoder(
        output_mp4_path=tmp_path / "out.mp4", fps=30, width=64, height=64
    )
    encoder.args = args
    encoder.start()
    return encoder


def _run_in_thread(fn, results: dict[str, object], key: str) -> threading.Thread:
    def target() -> None:
        try:
            results[key] = fn()
        except BaseException as exc:
            results[key] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


def test_abort_during_finish_terminates_ffmpeg(tmp_path: Path) -> None:
    encoder = _encoder(tmp_path, SLEEPER)
    proc = encoder._proc
    assert proc is not None
    results: dict[str, object] = {}
    finisher = _run_in_thread(lambda: encoder.finish(timeout_seconds=30.0), results, "finish")
    time.sleep(0.5)
    assert proc.poll() is None

    encoder.abort()

    assert proc.poll() is not None
    finisher.join(timeout=10.0)
    assert not finisher.is_alive()
    assert isinstance(results["finish"], EncoderError)


def test_finish_does_not_block_forever_on_stuck_writer(tmp_path: Path) -> None:
    encoder = _encoder(tmp_path, SLEEPER)
    proc = encoder._proc
    assert proc is not None
    results: dict[str, object] = {}
    writer = _run_in_thread(
        lambda: [encoder.write_frame(b"x" * 1_000_000) for _ in range(200)], results, "write"
    )
    time.sleep(0.5)
    assert writer.is_alive()

    started = time.monotonic()
    with pytest.raises(EncoderError):
        encoder.finish(timeout_seconds=1.0)

    assert time.monotonic() - started < 15.0
    assert proc.poll() is not None
    writer.join(timeout=10.0)
    assert not writer.is_alive()
    assert isinstance(results["write"], EncoderError)


def test_finish_timeout_still_closes_when_kill_wait_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    encoder = _encoder(tmp_path, STDIN_IGNORER_SIGTERM_PROOF)
    proc = encoder._proc
    assert proc is not None
    real_wait = proc.wait
    calls = {"n": 0}

    def flaky_wait(timeout: float | None = None) -> int:
        calls["n"] += 1
        if calls["n"] == 2:
            raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=timeout or 0)
        return real_wait(timeout=timeout)

    monkeypatch.setattr(proc, "wait", flaky_wait)

    with pytest.raises(EncoderError, match="timeout"):
        encoder.finish(timeout_seconds=0.5)

    assert proc.stdin is not None and proc.stdin.closed
    proc.kill()
    real_wait(timeout=5.0)
