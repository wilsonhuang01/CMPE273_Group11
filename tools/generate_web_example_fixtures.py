"""Regenerate deterministic large fixtures for the bundled website examples.

Run from any directory with Python 3.11+. Expected outputs use Python integers;
fixtures use the expanded input bounds and preserve the original small correctness cases.
"""

import json
from bisect import bisect_left, insort
from itertools import accumulate
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "examples"
ARRAY_COUNT = 200000
PREFIX_COUNT = 128000
SLOW_SUM_COUNT = 16384
SLOW_COUNT = 16384
CLEANUP_COUNT = 16384
SORT_COUNT = 8192
MATRIX_SIZE = 128
CONVOLUTION_COUNT = 1024


def line(values):
    return " ".join(map(str, values)) + "\n"


def array_input(values):
    return f"{len(values)}\n" + line(values)


def save(name, cases):
    folder = ROOT / name
    manifest_path = folder / "submission.json"
    manifest = json.loads(manifest_path.read_text())
    identifiers = {case[0] for case in cases}
    manifest["tests"] = [case for case in manifest["tests"] if case["id"] not in identifiers]
    for identifier, stdin, stdout in cases:
        (folder / f"tests/{identifier}.in").write_text(stdin)
        (folder / f"tests/{identifier}.out").write_text(stdout)
        manifest["tests"].append(
            {
                "id": identifier,
                "stdin": f"tests/{identifier}.in",
                "expected_stdout": f"tests/{identifier}.out",
                "args": [],
            }
        )
    manifest["benchmark_test_ids"] = [case[0] for case in cases]
    largest_output = max(
        len((folder / case["expected_stdout"]).read_bytes()) for case in manifest["tests"]
    )
    required_kib = max(64, (largest_output + 1023) // 1024)
    # Round up to a power of two, within the existing 1 MiB output contract.
    output_kib = 1 << (required_kib - 1).bit_length()
    if output_kib > 1024:
        raise ValueError(f"{name}: fixture output exceeds the 1 MiB limit")
    manifest["limits"]["output_kib"] = output_kib
    if name.endswith("-slow") or name == "insertion-sort":
        manifest["limits"]["run_wall_seconds"] = 10
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")


def generate():
    for name in ["sum-array", "sum-array-slow", "array-stats", "prefix-sum", "prefix-sum-slow"]:
        count = (
            SLOW_SUM_COUNT
            if name == "sum-array-slow"
            else (
                SLOW_COUNT
                if name == "prefix-sum-slow"
                else PREFIX_COUNT
                if name == "prefix-sum"
                else ARRAY_COUNT
            )
        )
        mixed = [((i * 7919) % 2000001) - 1000000 for i in range(count)]
        wide = [1000000] * count
        reverse = list(range(count, 0, -1))
        if name == "prefix-sum":
            # Grow the sequence while keeping each complete output below 1 MiB.
            mixed = [((i * 7919) % 2001) - 1000 for i in range(count)]
            wide = [10] * count
            reverse = [value // 4096 for value in reverse]
        cases = []
        for identifier, values in [
            ("large-mixed", mixed),
            ("large-wide", wide),
            ("large-reverse", reverse),
        ]:
            if name == "array-stats":
                output = line([min(values), max(values), sum(values)])
            elif name in {"prefix-sum", "prefix-sum-slow"}:
                output = line(accumulate(values))
            else:
                output = line([sum(values)])
            cases.append((identifier, array_input(values), output))
        save(name, cases)

    mixed = [((i * 7919) % 2000001) - 1000000 for i in range(ARRAY_COUNT)]
    count = CLEANUP_COUNT
    for name, reference, workloads in [
        (
            "sum-array-unused-variables",
            sum,
            [
                ("large-wide", [1000000, -1000000, 750000, 999999, 0, 1, -1, 43] * (count // 8)),
                ("large-mixed", mixed[:count]),
                ("large-reverse", list(range(count, 0, -1))),
            ],
        ),
        (
            "count-negatives-reparsed",
            lambda values: sum(value < 0 for value in values),
            [
                ("large-mixed", [-1000000, 0, 1000000, -9, 42, -999, -10, 0] * (count // 8)),
                ("large-all-negative", [-1000000] * count),
                ("large-nonnegative", [0, 1, 42, 1000000] * (count // 4)),
            ],
        ),
    ]:
        cases = []
        for identifier, values in workloads:
            rows = (values[start : start + 16] for start in range(0, len(values), 16))
            stdin = f"{len(values)}\n" + "".join(map(line, rows))
            cases.append((identifier, stdin, line([reference(values)])))
        save(name, cases)

    cases = []
    for identifier, a, b in [
        ("large-mixed", mixed, list(reversed(mixed))),
        ("large-wide", [1000000] * ARRAY_COUNT, [1000000] * ARRAY_COUNT),
        ("large-cancellation", [1000000] * ARRAY_COUNT, [1000000, -1000000] * (ARRAY_COUNT // 2)),
    ]:
        stdin = f"{ARRAY_COUNT}\n" + "".join(line(pair) for pair in zip(a, b, strict=True))
        cases.append((identifier, stdin, line([sum(x * y for x, y in zip(a, b, strict=True))])))
    save("dot-product", cases)

    cases = []
    for identifier, values in [
        ("large-mixed", [(i * 7) % 10 for i in range(ARRAY_COUNT)]),
        ("large-repeated", [9] * ARRAY_COUNT),
        ("large-skewed", [0] * (ARRAY_COUNT - 1) + [9]),
    ]:
        cases.append((identifier, array_input(values), line(values.count(i) for i in range(10))))
    save("histogram", cases)

    save(
        "insertion-sort",
        [
            (identifier, array_input(values), line(sorted(values)))
            for identifier, values in [
                ("large-mixed", mixed[:SORT_COUNT]),
                ("large-reverse", list(range(SORT_COUNT, 0, -1))),
                ("large-duplicates", [(i * 13) % 17 - 8 for i in range(SORT_COUNT)]),
            ]
        ],
    )

    cases = []
    for identifier, target, values in [
        ("large-late-match", -1, list(range(ARRAY_COUNT - 2)) + [-1, -1]),
        ("large-missing", -1, list(range(ARRAY_COUNT))),
        ("large-last-match", -1, list(range(ARRAY_COUNT - 1)) + [-1]),
    ]:
        expected = next((i for i, value in enumerate(values) if value == target), -1)
        cases.append((identifier, f"{ARRAY_COUNT} {target}\n" + line(values), line([expected])))
    save("linear-search", cases)

    for name in ["distinct-count-slow", "inversion-count-slow"]:
        cases = []
        for identifier, values in [
            ("large-mixed", mixed[:SLOW_COUNT]),
            ("large-reverse", list(range(SLOW_COUNT, 0, -1))),
            ("large-duplicates", [(i * 13) % 17 - 8 for i in range(SLOW_COUNT)]),
        ]:
            if name == "distinct-count-slow":
                expected = len(set(values))
            else:
                # Independent reference: traverse right to left and use a sorted
                # suffix to count strictly smaller values, preserving duplicates.
                suffix = []
                expected = 0
                for value in reversed(values):
                    expected += bisect_left(suffix, value)
                    insort(suffix, value)
            cases.append((identifier, array_input(values), line([expected])))
        save(name, cases)

    size = MATRIX_SIZE
    a = [[((i * size + j) * 37) % 2001 - 1000 for j in range(size)] for i in range(size)]
    dense = [[((i * size + j) * 53) % 2001 - 1000 for j in range(size)] for i in range(size)]
    identity = [[int(i == j) for j in range(size)] for i in range(size)]
    zeros = [[0] * size for _ in range(size)]
    cases = []
    for identifier, b in [
        ("large-dense", dense),
        ("large-identity", identity),
        ("large-zero", zeros),
    ]:
        output = [
            [
                sum(x * y for x, y in zip(row, column, strict=True))
                for column in zip(*b, strict=True)
            ]
            for row in a
        ]
        cases.append(
            (identifier, f"{size}\n" + "".join(map(line, a + b)), "".join(map(line, output)))
        )
    save("matrix-multiply", cases)

    # Match the expanded 1,024-element input contract.
    size = CONVOLUTION_COUNT
    a = [(i * 37) % 2001 - 1000 for i in range(size)]
    cases = []
    for identifier, x, y in [
        ("max-mixed", a, list(reversed(a))),
        ("max-wide", [1000] * size, [1000] * size),
        ("max-impulse", a, [1] + [0] * (size - 1)),
    ]:
        output = [
            sum(x[i] * y[k - i] for i in range(max(0, k - size + 1), min(k + 1, size)))
            for k in range(2 * size - 1)
        ]
        cases.append((identifier, f"{size}\n" + line(x) + line(y), line(output)))
    save("convolution", cases)


if __name__ == "__main__":
    generate()
