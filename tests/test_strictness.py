"""Acceptance presets affect qualification while keeping execution policy immutable."""

import copy
import json
from unittest.mock import Mock

import pytest
from test_benchmark import raw_data
from test_dispatch import submitted as submitted

from compiler_optimizer.runtime.coordinator import CoordinatorService
from compiler_optimizer.shared.benchmarking import BenchmarkPlan, analyze
from compiler_optimizer.shared.manifest import ContractError
from compiler_optimizer.shared.selection import SelectionPolicy, weighted_statistics
from compiler_optimizer.shared.strictness import (
    CUSTOM_BOUNDS,
    PRESETS,
    apply_strictness,
    decode_custom_policy,
    encode_custom_policy,
    policy_summary,
    validate_policy_request,
)
from compiler_optimizer.shared.v1 import contracts_pb2 as pb
from compiler_optimizer.shared.workflow import default_workflow, validate_workflow
from compiler_optimizer.storage import Repository
from compiler_optimizer.storage.errors import ConflictError


@pytest.mark.parametrize(
    ("preset", "memory_limit", "runtime_limit"),
    [("strict", 0.10, 0.05), ("balanced", 0.20, 0.10), ("relaxed", 0.30, 0.15)],
)
def test_presets_freeze_valid_thresholds_without_weakening_correctness(
    preset, memory_limit, runtime_limit
):
    original = default_workflow()
    before = copy.deepcopy(original)
    configured = apply_strictness(original, preset)
    validate_workflow(configured)
    assert original == before
    for key in set(original) - {"benchmark_plan", "selection_policy"}:
        assert original[key] == configured[key]
    summary = policy_summary(configured, preset)
    assert summary["preset"] == preset
    assert summary["minimum_sample_seconds"] > 0
    assert summary["maximum_memory_regression"] == memory_limit
    assert summary["maximum_runtime_regression"] == runtime_limit


def test_relaxed_accepts_large_improvement_with_fourteen_percent_variability():
    for preset, expected in (("strict", False), ("balanced", True), ("relaxed", True)):
        config = apply_strictness(default_workflow(), preset)
        plan = BenchmarkPlan.parse(config["benchmark_plan"])
        raw = raw_data(plan)
        for phase in ("warmups", "pairs"):
            for index, pair in enumerate(raw["cases"]["work"][phase]):
                pair["samples"]["baseline"]["wall_seconds"] = 0.0116
                pair["samples"]["candidate"]["wall_seconds"] = [0.00172, 0.002, 0.00228][index % 3]
        report = analyze(raw, plan, ["work"])
        assert report["qualified"] is expected
        if expected:
            policy = SelectionPolicy.parse(config["selection_policy"])
            assert weighted_statistics(raw, plan, ["work"], policy, 3)["reliable"]
        else:
            assert "unstable_runtime" in report["cases"]["work"]["reasons"]
    raw["cases"]["work"]["pairs"][0]["samples"]["candidate"]["output_valid"] = False
    with pytest.raises(ContractError, match="unsuccessful"):
        analyze(raw, plan, ["work"])


def test_preset_survives_restart_and_retry_but_identity_cannot_change(submitted):
    repo, _, submission = submitted
    submission.strictness_policy = "relaxed"
    base = default_workflow()
    repo.save_submission(submission, execution=base)
    task = submission.meta.task_id
    frozen = repo.get_execution(task)
    assert frozen["configuration"]["benchmark_plan"]["maximum_relative_mad"] == 0.30
    restarted = Repository(repo.root)
    assert (
        restarted.save_submission(submission, execution=apply_strictness(base, "strict")) is False
    )
    assert restarted.get_execution(task) == frozen
    status = CoordinatorService(restarted).GetOptimizationResult(
        pb.OptimizationQuery(task_id=task), Mock()
    )
    assert json.loads(status.acceptance_policy_json)["preset"] == "relaxed"
    submission.strictness_policy = "strict"
    with pytest.raises(ConflictError):
        restarted.save_submission(submission, execution=base)


@pytest.mark.parametrize("value", ["arbitrary", "RELAXED", None, 0, {}])
def test_invalid_presets_are_rejected(value):
    with pytest.raises(ContractError):
        apply_strictness(default_workflow(), value)


def custom_criteria():
    return dict(
        variability_percent=20,
        minimum_gain_percent=4,
        memory_regression_percent=7,
        runtime_regression_percent=8,
        minimum_runtime_ms=0.5,
        significance_percent=5,
        weighted_gain_percent=1,
    )


def test_updated_presets_match_requested_thresholds():
    assert PRESETS["strict"]["variability"] == 0.10
    assert PRESETS["balanced"]["variability"] == 0.15
    assert PRESETS["relaxed"]["minimum_gain"] == 0.03
    assert all(preset["minimum_seconds"] == 0.0005 for preset in PRESETS.values())


def test_custom_values_are_validated_converted_and_frozen(submitted):
    repo, _, submission = submitted
    criteria = custom_criteria()
    submission.strictness_policy = "custom"
    submission.custom_policy_json = encode_custom_policy("custom", criteria)
    repo.save_submission(submission, execution=default_workflow())
    task = submission.meta.task_id
    config = repo.get_execution(task)["configuration"]
    validate_workflow(config)
    assert config["benchmark_plan"]["maximum_relative_mad"] == 0.20
    assert config["benchmark_plan"]["maximum_memory_regression"] == 0.07
    assert config["benchmark_plan"]["maximum_runtime_regression"] == 0.08
    assert config["benchmark_plan"]["minimum_sample_seconds"] == 0.0005
    assert policy_summary(config, "custom")["preset"] == "custom"
    criteria["variability_percent"] = 30
    submission.custom_policy_json = encode_custom_policy("custom", criteria)
    with pytest.raises(ConflictError):
        repo.save_submission(submission, execution=default_workflow())
    assert repo.get_execution(task)["configuration"] == config


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        "20",
        "<script>",
        [],
        {},
        float("nan"),
        float("inf"),
        -1,
        101,
        1e300,
        1e-9,
        1.1234567,
    ],
)
def test_invalid_custom_numbers_are_rejected(value):
    criteria = custom_criteria()
    criteria["variability_percent"] = value
    with pytest.raises(ContractError):
        validate_policy_request("custom", criteria)


@pytest.mark.parametrize("key", CUSTOM_BOUNDS)
def test_custom_boundaries_and_field_completeness(key):
    for bound in CUSTOM_BOUNDS[key]:
        criteria = {**custom_criteria(), key: bound}
        assert validate_policy_request("custom", criteria)[key] == bound
        validate_workflow(apply_strictness(default_workflow(), "custom", criteria))
    criteria = custom_criteria()
    del criteria[key]
    with pytest.raises(ContractError):
        validate_policy_request("custom", criteria)
    with pytest.raises(ContractError):
        validate_policy_request("balanced", custom_criteria())


@pytest.mark.parametrize(
    "encoded", ["{}", "null", "[]", "{", '{"x":1,"x":2}', '"<script>"', " " * 2049]
)
def test_rpc_custom_json_rejects_malformed_ambiguous_or_oversized_input(encoded):
    with pytest.raises(ContractError):
        decode_custom_policy("custom", encoded)
    with pytest.raises(ContractError):
        decode_custom_policy("balanced", encoded)
