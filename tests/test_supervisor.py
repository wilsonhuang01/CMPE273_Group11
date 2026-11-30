"""Native child timing stays separate from supervision and deadline enforcement."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from compiler_optimizer.workers import supervisor


def native_fixture(monkeypatch, usage, *, duration=0.03):
    popen = subprocess.Popen
    is_file = Path.is_file

    def launch(argv, **kwargs):
        assert argv[0] == "/opt/compiler-worker/measure"
        # A trusted local fixture stands in for the Linux-only launcher.
        for key in ("cwd", "user", "group", "extra_groups", "preexec_fn"):
            kwargs.pop(key)
        return popen([sys.executable, "-c", f"import time; time.sleep({duration})"], **kwargs)

    def read_usage(path, *args, **kwargs):
        assert str(path) == "/work/run/usage.json"
        time.sleep(0.05)  # Reporting overhead must not become benchmark time.
        return json.dumps(usage)

    monkeypatch.setattr(supervisor.subprocess, "Popen", launch)
    monkeypatch.setattr(supervisor, "_oom_count", lambda: 0)
    monkeypatch.setattr(
        Path, "is_file", lambda p: str(p) == "/opt/compiler-worker/measure" or is_file(p)
    )
    monkeypatch.setattr(Path, "read_text", read_usage)


@pytest.mark.parametrize("returncode", [0, 7, -11])
def test_native_wall_time_excludes_supervision_and_reporting(monkeypatch, returncode):
    native_fixture(
        monkeypatch,
        {
            "error": 0,
            "returncode": returncode,
            "peak_memory_bytes": 4096,
            "cpu_seconds": 0.001,
            "wall_seconds": 0.002,
        },
    )
    started = time.perf_counter()
    result = supervisor.execute(["/fixture"], b"", 2, 1024, compile_mode=False)
    assert time.perf_counter() - started >= 0.08
    assert result["wall_seconds"] == 0.002
    assert result["returncode"] == returncode
    assert result["failure"] == (
        "signal" if returncode < 0 else "nonzero_exit" if returncode else None
    )


@pytest.mark.parametrize("wall", [None, True, 0, -1, float("nan"), float("inf"), 1000])
def test_invalid_native_wall_time_fails_closed(monkeypatch, wall):
    native_fixture(
        monkeypatch,
        {"error": 0, "returncode": 0, "peak_memory_bytes": 4096, "wall_seconds": wall},
    )
    with pytest.raises(RuntimeError, match="invalid native child wall time"):
        supervisor.execute(["/fixture"], b"", 2, 1024, compile_mode=False)


def test_native_timeout_still_uses_outer_clock(monkeypatch):
    native_fixture(monkeypatch, {}, duration=10)
    monkeypatch.setattr(Path, "read_text", lambda *a, **k: pytest.fail("read timed-out usage"))
    result = supervisor.execute(["/fixture"], b"", 0.05, 1024, compile_mode=False)
    assert result["failure"] == "timeout"
    assert result["wall_seconds"] >= 0.05
