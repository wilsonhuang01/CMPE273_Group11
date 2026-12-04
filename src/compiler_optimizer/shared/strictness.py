"""Named acceptance thresholds, frozen per submission without relaxing correctness."""

import copy
import json
import math

from compiler_optimizer.shared.benchmarking import BenchmarkPlan
from compiler_optimizer.shared.manifest import ContractError, require
from compiler_optimizer.shared.selection import SelectionPolicy

PRESETS = {
    "strict": {
        "variability": 0.10,
        "minimum_gain": 0.10,
        "memory_regression": 0.10,
        "runtime_regression": 0.05,
        "minimum_seconds": 0.0005,
        "alpha": 0.025,
        "weighted_gain": 0.02,
    },
    "balanced": {
        "variability": 0.15,
        "minimum_gain": 0.05,
        "memory_regression": 0.20,
        "runtime_regression": 0.10,
        "minimum_seconds": 0.0005,
        "alpha": 0.05,
        "weighted_gain": 0.01,
    },
    "relaxed": {
        "variability": 0.30,
        "minimum_gain": 0.03,
        "memory_regression": 0.30,
        "runtime_regression": 0.15,
        "minimum_seconds": 0.0005,
        "alpha": 0.10,
        "weighted_gain": 0.005,
    },
}

# User-facing units: percentages and milliseconds. Match the underlying plan bounds.
CUSTOM_BOUNDS = {
    "variability_percent": (0, 100),
    "minimum_gain_percent": (0.01, 99),
    "memory_regression_percent": (0, 100),
    "runtime_regression_percent": (0, 100),
    "minimum_runtime_ms": (0.001, 10000),
    "significance_percent": (0.0001, 10),
    "weighted_gain_percent": (0, 99),
}


def validate_strictness(value):
    require(
        isinstance(value, str) and value in {"", "custom", *PRESETS}, "invalid strictness policy"
    )


def validate_policy_request(preset, criteria=None):
    validate_strictness(preset)
    if preset != "custom":
        require(criteria is None, "custom criteria require the custom policy")
        return None
    require(
        isinstance(criteria, dict) and set(criteria) == set(CUSTOM_BOUNDS),
        "custom policy requires every criterion and no unknown fields",
    )
    normalized = {}
    for key, (low, high) in CUSTOM_BOUNDS.items():
        value = criteria[key]
        require(
            type(value) in (int, float)
            and low <= value <= high
            and math.isfinite(value)
            and value == round(value, 6),
            f"invalid custom criterion: {key}",
        )
        normalized[key] = 0 if value == 0 else value
    return normalized


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate request field")
        result[key] = value
    return result


def encode_custom_policy(preset, criteria=None):
    criteria = validate_policy_request(preset, criteria)
    return (
        ""
        if criteria is None
        else json.dumps(criteria, sort_keys=True, separators=(",", ":"), allow_nan=False)
    )


def decode_custom_policy(preset, encoded):
    require(isinstance(encoded, str) and len(encoded) <= 2048, "custom policy exceeds size limit")
    validate_strictness(preset)
    if preset != "custom":
        require(not encoded, "custom criteria require the custom policy")
        return None
    try:
        criteria = json.loads(encoded, object_pairs_hook=unique_object) if encoded else None
    except (ValueError, RecursionError):
        raise ContractError("invalid custom policy JSON") from None
    return validate_policy_request(preset, criteria)


def apply_strictness(configuration, preset, criteria=None):
    criteria = validate_policy_request(preset, criteria)
    if not preset:
        return copy.deepcopy(configuration)
    result = copy.deepcopy(configuration)
    values = (
        PRESETS[preset]
        if preset != "custom"
        else {
            "variability": criteria["variability_percent"] / 100,
            "minimum_gain": criteria["minimum_gain_percent"] / 100,
            "memory_regression": criteria["memory_regression_percent"] / 100,
            "runtime_regression": criteria["runtime_regression_percent"] / 100,
            "minimum_seconds": criteria["minimum_runtime_ms"] / 1000,
            "alpha": criteria["significance_percent"] / 100,
            "weighted_gain": criteria["weighted_gain_percent"] / 100,
        }
    )
    benchmark = result["benchmark_plan"]
    benchmark.update(
        schema_version=2,
        objective=benchmark.get("objective", "runtime"),
        maximum_runtime_regression=values["runtime_regression"],
        maximum_relative_mad=values["variability"],
        minimum_relative_improvement=values["minimum_gain"],
        maximum_memory_regression=values["memory_regression"],
        minimum_sample_seconds=values["minimum_seconds"],
        alpha=values["alpha"],
    )
    result["selection_policy"].update(
        minimum_weighted_gain=values["weighted_gain"], alpha=values["alpha"]
    )
    return result


def policy_summary(configuration, preset):
    validate_strictness(preset)
    benchmark = BenchmarkPlan.parse(configuration["benchmark_plan"])
    selection = SelectionPolicy.parse(configuration["selection_policy"])
    return {
        "preset": preset or "default",
        "maximum_relative_mad": benchmark.maximum_relative_mad,
        "minimum_relative_improvement": benchmark.minimum_relative_improvement,
        "maximum_memory_regression": benchmark.maximum_memory_regression,
        "maximum_runtime_regression": benchmark.maximum_runtime_regression,
        "minimum_sample_seconds": benchmark.minimum_sample_seconds,
        "benchmark_alpha": benchmark.alpha,
        "selection_alpha": selection.alpha,
        "minimum_weighted_gain": selection.minimum_weighted_gain,
    }
