"""Validate bounded, advisory baseline measurements carried in generator requests."""

import json
import math
import re

from compiler_optimizer.shared.manifest import require

MAX_PROFILE_CASES = 2


def seconds(value):
    return type(value) in (float, int) and 0 <= value <= 86400 and math.isfinite(value)


def parse_baseline_profile(data):
    require(isinstance(data, str) and len(data.encode()) <= 4096, "baseline profile too large")
    value = json.loads(data)
    require(
        isinstance(value, dict)
        and set(value) == {"schema_version", "workloads"}
        and type(value["schema_version"]) is int
        and value["schema_version"] == 1
        and isinstance(value["workloads"], list)
        and 1 <= len(value["workloads"]) <= MAX_PROFILE_CASES,
        "invalid baseline profile",
    )
    fields = {"test_id", "stdin_bytes", "argc", "wall_seconds", "cpu_seconds"}
    for case in value["workloads"]:
        require(
            isinstance(case, dict)
            and set(case) in (fields, fields | {"scanf"})
            and isinstance(case["test_id"], str)
            and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", case["test_id"])
            and type(case["stdin_bytes"]) is int
            and 0 <= case["stdin_bytes"] <= 10 * 1024**2
            and type(case["argc"]) is int
            and 0 <= case["argc"] <= 32
            and seconds(case["wall_seconds"])
            and case["wall_seconds"] > 0
            and (case["cpu_seconds"] is None or seconds(case["cpu_seconds"])),
            "invalid baseline workload measurement",
        )
        if "scanf" in case:
            sample = case["scanf"]
            require(
                isinstance(sample, dict)
                and set(sample) == {"calls", "cpu_seconds", "profiled_process_cpu_seconds"}
                and type(sample["calls"]) is int
                and 0 < sample["calls"] < 2**63
                and seconds(sample["cpu_seconds"])
                and seconds(sample["profiled_process_cpu_seconds"])
                and 0 < sample["cpu_seconds"] <= sample["profiled_process_cpu_seconds"],
                "invalid scanf CPU attribution",
            )
    return value
