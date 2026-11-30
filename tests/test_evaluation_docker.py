"""Native measurement v2 integration on either supported Docker CPU architecture."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_baseline_docker import package

from compiler_optimizer.evaluation.__main__ import native_target
from compiler_optimizer.storage import Repository
from compiler_optimizer.workers.baseline import run_baseline
from compiler_optimizer.workers.docker_runner import DockerRunner
from compiler_optimizer.workers.targets import DEFAULT_IMAGES

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(
        os.environ.get("EVALUATION_DOCKER_TESTS") != "1",
        reason="set EVALUATION_DOCKER_TESTS=1 after building native image",
    ),
]


def test_native_wall_time_excludes_launcher_setup_and_usage_writes():
    """Compile the real launcher with delays outside the child timing boundary."""
    root = Path(__file__).resolve().parents[1]
    source = (root / "docker/measure.c").read_text()
    source = source.replace("    char signal;", "    usleep(200000);\n    char signal;")
    source = source.replace("    int descriptor =", "    usleep(200000);\n    int descriptor =")
    script = r"""
import json, pathlib, subprocess, sys, time
fixture = json.load(sys.stdin)
for name, content in fixture.items():
    pathlib.Path('/tmp', name).write_text(content)
subprocess.run(['clang-18', '-O2', '-Wall', '-Wextra', '-Werror',
                '/tmp/measure.c', '-o', '/tmp/measure'], check=True)
started = time.monotonic()
subprocess.run(['/tmp/measure', '/bin/sleep', '0.05'], check=True)
elapsed = time.monotonic() - started
usage = json.loads(pathlib.Path('/work/run/usage.json').read_text())
assert usage['error'] == usage['returncode'] == 0, usage
assert usage['wall_seconds'] >= 0.04, usage
assert elapsed - usage['wall_seconds'] >= 0.35, (elapsed, usage)
"""
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:exec",
            "--tmpfs",
            "/work/run",
            "--entrypoint",
            "python3",
            os.environ.get("COMPILER_IMAGE", DEFAULT_IMAGES[native_target()]),
            "-c",
            script,
        ],
        input=json.dumps(
            {"measure.c": source, "perf.h": (root / "docker/perf.h").read_text()}
        ).encode(),
        check=True,
        timeout=60,
    )


def test_native_launcher_cannot_forge_rss_or_fork(tmp_path):
    target = native_target()
    runner = DockerRunner(
        DEFAULT_IMAGES[target], target=target, watchdog_directory=tmp_path / "watchdogs"
    )
    assert runner.native_execution and runner.measurement_version == 2
    source = r"""
#include <errno.h>
#include <stdio.h>
#include <sys/types.h>
#include <unistd.h>
int main(void) {
    if (geteuid() != 10001 || getegid() != 10001) return 10;
    if (fopen("/work/run/usage.json", "w") != NULL) return 11;
    errno = 0;
    if (fork() != -1 || (errno != EAGAIN && errno != EPERM)) return 12;
    int count, x; long long sum = 0;
    if (scanf("%d", &count) != 1) return 2;
    while (count--) { if (scanf("%d", &x) != 1) return 2; sum += x; }
    printf("%lld\n", sum);
    return 0;
}
"""
    result = run_baseline(package(tmp_path, source), Repository(tmp_path / "state"), runner)
    assert result.WhichOneof("outcome") == "success", result
    assert result.success.benchmarks[0].peak_memory_bytes > 0
