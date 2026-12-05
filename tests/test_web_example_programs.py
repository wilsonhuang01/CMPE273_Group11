"""Compile trusted bundled C17 programs and check their committed output fixtures."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from compiler_optimizer.workers.package import read_package

ROOT = Path(__file__).resolve().parents[1] / "examples"


BENCHMARK_SIZES = {
    "sum-array": 200000,
    "dot-product": 200000,
    "array-stats": 200000,
    "matrix-multiply": 128,
    "prefix-sum": 128000,
    "histogram": 200000,
    "insertion-sort": 8192,
    "linear-search": 200000,
    "convolution": 1024,
    "sum-array-slow": 16384,
    "prefix-sum-slow": 16384,
    "distinct-count-slow": 16384,
    "inversion-count-slow": 16384,
    "sum-array-unused-variables": 16384,
    "count-negatives-reparsed": 16384,
}


@pytest.mark.parametrize("name", BENCHMARK_SIZES)
def test_bundled_program(name, tmp_path):
    compiler = shutil.which("cc")
    if not compiler:
        pytest.skip("A C compiler is required")
    folder = ROOT / name
    package = read_package(folder)  # Validate manifest, package size, and fixture references.
    manifest = json.loads(package.files["submission.json"])
    assert len(manifest["benchmark_test_ids"]) == 3
    for case in manifest["tests"]:
        if case["id"] not in manifest["benchmark_test_ids"]:
            continue
        dimensions = (folder / case["stdin"]).read_text().split()
        count = int(dimensions[0])
        assert count == BENCHMARK_SIZES[name]
        if name == "convolution":
            assert count == 1024  # Match the expanded convolution contract.
            assert len(dimensions) == 1 + 2 * count
        elif name == "matrix-multiply":
            assert count * count >= 1000
            assert len(dimensions) == 1 + 2 * count * count
        else:
            assert count >= 1000
            extra = 1 if name == "linear-search" else 0
            width = 2 if name == "dot-product" else 1
            assert len(dimensions) == 1 + extra + width * count
    binary = tmp_path / name
    subprocess.run(
        [
            compiler,
            "-std=c17",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            str(folder / "main.c"),
            "-o",
            str(binary),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    for case in manifest["tests"]:
        result = subprocess.run(
            [str(binary)],
            input=(folder / case["stdin"]).read_bytes(),
            capture_output=True,
            timeout=manifest["limits"]["run_wall_seconds"],
            check=False,
        )
        assert result.returncode == 0, case["id"]
        assert len(result.stdout) + len(result.stderr) <= manifest["limits"]["output_kib"] * 1024
        assert result.stdout == (folder / case["expected_stdout"]).read_bytes(), case["id"]
    for invalid in [b"", b"-1\n", f"{BENCHMARK_SIZES[name] + 1}\n".encode(), b"1\n"]:
        result = subprocess.run(
            [str(binary)],
            input=invalid,
            capture_output=True,
            timeout=manifest["limits"]["run_wall_seconds"],
            check=False,
        )
        assert result.returncode != 0
