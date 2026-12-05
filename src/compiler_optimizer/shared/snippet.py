"""Bounds and validation for the advisory snippet behavior contract."""

import json
import re

from compiler_optimizer.shared.manifest import require

MAX_SOURCE_BYTES = 32 * 1024
MAX_BEHAVIOR_BYTES = 64 * 1024
LIST_FIELDS = ("inputs", "outputs", "side_effects", "bounds", "missing_context")
WORKLOAD_KINDS = ("ordinary", "boundary", "error", "benchmark", "holdout")


def validate_design(cases):
    require(isinstance(cases, list) and len(cases) <= 10, "invalid workload design")
    for case in cases:
        require(
            isinstance(case, dict)
            and set(case) == {"kind", "shape", "args", "input"}
            and case["kind"] in WORKLOAD_KINDS
            and isinstance(case["shape"], str)
            and 0 < len(case["shape"]) <= 240,
            "invalid workload description",
        )
        args = case["args"]
        require(
            isinstance(args, list)
            and len(args) <= 32
            and all(
                isinstance(arg, str) and "\0" not in arg and len(arg.encode()) <= 1024
                for arg in args
            ),
            "invalid workload arguments",
        )
        data = case["input"]
        if isinstance(data, str):
            require(len(data.encode()) <= 8192, "literal workload too large")
        else:
            require(
                isinstance(data, dict)
                and set(data) == {"length", "low", "high", "order"}
                and type(data["length"]) is int
                and 0 <= data["length"] <= 16384
                and all(
                    type(data[key]) is int and abs(data[key]) <= 1000000 for key in ("low", "high")
                )
                and data["low"] <= data["high"]
                and data["order"] in ("random", "ascending", "descending"),
                "invalid counted integer workload",
            )
    require(not cases or any(case["kind"] == "holdout" for case in cases), "missing holdout")
    return cases


def validate_behavior(value):
    require(
        isinstance(value, dict)
        and {"kind", "entry_point", "summary", *LIST_FIELDS} <= set(value)
        and set(value) <= {"kind", "entry_point", "summary", "measured_workloads", *LIST_FIELDS},
        "reply must contain exactly the specified behavior fields",
    )
    kind, entry = value["kind"], value["entry_point"]
    require(
        (kind == "unknown" and entry is None)
        or (kind == "program" and entry == "main")
        or (
            kind == "function"
            and isinstance(entry, str)
            and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,127}", entry)
            and entry != "main"
        ),
        "kind and entry_point disagree",
    )
    summary = value["summary"]
    require(
        isinstance(summary, str) and bool(summary.strip()) and len(summary) <= 1024,
        "invalid summary",
    )
    for field in LIST_FIELDS:
        items = value[field]
        require(
            isinstance(items, list)
            and len(items) <= 12
            and all(
                isinstance(item, str) and bool(item.strip()) and len(item) <= 512 for item in items
            ),
            f"invalid behavior list: {field}",
        )
    if "measured_workloads" in value:
        workloads = value["measured_workloads"]
        require(isinstance(workloads, list) and len(workloads) <= 10, "invalid workloads")
        require(
            all(isinstance(item, str) and len(item) <= 512 for item in workloads),
            "invalid workload summary",
        )
    require(len(json.dumps(value).encode()) <= MAX_BEHAVIOR_BYTES, "behavior report too large")
    return value


def parse_behavior(data):
    require(len(data.encode()) <= MAX_BEHAVIOR_BYTES, "behavior context too large")
    return validate_behavior(json.loads(data))
