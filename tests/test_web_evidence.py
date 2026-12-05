"""Synthetic task snapshots exercise evidence boundaries independently of live data."""

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from google.protobuf.json_format import ParseDict
from test_web import create_app, validate

from compiler_optimizer.client import message_json
from compiler_optimizer.shared.manifest import ContractError
from compiler_optimizer.shared.transfer import content_reference
from compiler_optimizer.shared.v1 import contracts_pb2 as pb
from compiler_optimizer.web.adapter import Adapter, Settings
from compiler_optimizer.web.evidence import Evidence, metric
from compiler_optimizer.workers.package import bundle

TestClient = pytest.importorskip("fastapi.testclient").TestClient


@pytest.fixture
def snapshot(tmp_path):
    root = tmp_path / "snapshot"
    (root / "artifacts").mkdir(parents=True)
    task_id, proposal_id, job_id = (str(uuid4()) for _ in range(3))
    catalog = {"task_id": task_id, "artifacts": []}

    def put(data, kind="evidence", owner="task"):
        if isinstance(data, dict):
            data = json.dumps(data).encode()
        ref = message_json(content_reference(data))
        ref["size_bytes"] = int(ref["size_bytes"])
        (root / "artifacts" / ref["sha256"]).write_bytes(data)
        catalog["artifacts"].append({"artifact": ref, "kind": kind, "owner_id": owner})
        return ref

    original = put(bundle({"main.c": b"int main(void) { return 0; }\n"}), "source")
    candidate_source = put(
        bundle({"main.c": b"/* <script>test</script> */\nint main(void) { return 0; }\n"}),
        "source",
        proposal_id,
    )
    correctness = {
        "schema_version": 1,
        "task_id": task_id,
        "proposal_id": proposal_id,
        "candidate_source_sha256": candidate_source["sha256"],
        "sanitizer": "undefined",
        "checks": [
            {"phase": "differential", "kind": "supplied", "test_id": "mixed", "passed": True},
            {"phase": "sanitizer", "test_id": "mixed", "passed": True},
        ],
    }
    correctness["compiler_image"] = "sha256:" + "a" * 64
    environment = {
        "native_execution": True,
        "execution_target": "linux-aarch64",
        "cpu_model": "Test CPU",
        "engine_id": str(uuid4()),
        "cpu_id": 0,
    }
    raw = {
        "schema_version": 1,
        "status": "completed",
        "environment_before": environment,
        "environment_after": environment.copy(),
        "cases": {
            "mixed": {
                "pairs": [
                    {
                        "samples": {
                            role: {
                                "returncode": 0,
                                "output_valid": True,
                                "failure": None,
                                "build_profile": "normal",
                            }
                            for role in ("baseline", "candidate")
                        }
                    }
                    for _ in range(3)
                ]
            }
        },
    }
    benchmark = {
        "schema_version": 1,
        "task_id": task_id,
        "job_id": job_id,
        "candidate_source_sha256": candidate_source["sha256"],
        "compiler": {"executable": "clang", "version": "18.1.3", "target": "linux-aarch64"},
        "compiler_image": "sha256:" + "a" * 64,
        "raw": put(raw),
        "plan": put({"schema_version": 1, "repetitions": 3}),
        "analysis": {
            "qualified": False,
            "cases": {
                "mixed": {
                    "baseline_median_seconds": 1.0,
                    "candidate_median_seconds": 0.99,
                    "baseline_peak_memory_bytes": 1048576,
                    "candidate_peak_memory_bytes": 1048576,
                    "median_gain_lower_bound": -0.1,
                    "per_case_alpha": 0.05,
                }
            },
        },
    }
    evaluation = {
        "schema_version": 1,
        "task_id": task_id,
        "proposal_id": proposal_id,
        "recovery": None,
        "reviews": {
            "critic": {
                "schema_version": 1,
                "task_id": task_id,
                "proposal_id": proposal_id,
                "verdict": "approve",
                "summary": "secret/raw-text",
            }
        },
    }
    row = {
        "proposal_id": proposal_id,
        "state": "excluded",
        "reasons": ["benchmark_not_qualified"],
        "source_sha256": candidate_source["sha256"],
        "verification_job_id": job_id,
        "correctness_report": put(correctness),
        "evaluation": put(evaluation),
        "benchmark_report": put(benchmark),
    }
    benchmark["correctness_sha256"] = row["correctness_report"]["sha256"]
    row["benchmark_report"] = put(benchmark)
    report = {
        "schema_version": 1,
        "task_id": task_id,
        "status": "retained_baseline",
        "reason": "no_reliable_improvement",
        "selected_source": original,
        "selected_proposal_id": None,
        "candidates": [row],
    }

    def publish():
        report_ref = put(report, "selection-result")
        result = pb.OptimizationResult(
            task_id=task_id,
            status="completed",
            stage="completed",
            report_json=json.dumps({"reason": "untrusted_summary"}),
        )
        result.report.CopyFrom(ParseDict(report_ref, pb.ArtifactRef()))
        result.selected_source.bundle.CopyFrom(
            ParseDict(report["selected_source"], pb.ArtifactRef())
        )
        (root / "result.json").write_text(json.dumps(message_json(result)))
        (root / "report.json").write_text(json.dumps(report))
        (root / "selected-source.zip").write_bytes(
            (root / "artifacts" / report["selected_source"]["sha256"]).read_bytes()
        )
        (root / "artifacts.json").write_text(json.dumps(catalog))
        rpc.status.return_value = result
        # Republishing stands in for a different finished task: drop the saved view so the
        # next read rebuilds and re-validates it.
        ledger = tmp_path / "ledger.sqlite3"
        if ledger.exists():
            with sqlite3.connect(ledger) as db:
                db.execute("DELETE FROM task_views")

    rpc = Mock()
    rpc.download.side_effect = lambda _id, destination, **_: Path(
        shutil.copytree(root, destination)
    )
    adapter = Adapter(Settings(ledger=tmp_path / "ledger.sqlite3"), lambda _: rpc)
    publish()
    return locals()


def test_retained_result_uses_immutable_report_and_separates_candidate_measurements(snapshot):
    task = snapshot["adapter"].get_task(snapshot["task_id"])
    validate("task", task)
    assert task["result"]["outcome"] == "baseline_retained"
    assert task["result"]["reason"] == "no_reliable_improvement"
    assert task["result"]["runtime"] is None
    candidate = task["result"]["candidates"][0]
    assert len(candidate["checks"]) == 3
    assert all("generated" not in c["name"] for c in candidate["checks"])
    measured = candidate["measurements"][0]
    assert measured["runtime"]["baseline"] == 1000
    assert measured["peak_memory"]["baseline"] == 1024
    assert measured["runtime"]["repetitions"] == 3
    assert "lower bound" in measured["runtime"]["uncertainty"]
    assert measured["peak_memory"]["uncertainty"] is None
    assert measured["performance_qualified"] is False
    assert task["execution_mode"] == "native"
    assert task["sources"]["original"] == task["sources"]["selected"]
    assert "secret/raw-text" not in json.dumps(task)


@pytest.mark.parametrize("has_details", [True, False])
@pytest.mark.parametrize(("verdict", "outcome"), [("reject", "rejected"), ("abstain", "abstained")])
def test_task_exposes_recorded_critic_explanation(snapshot, has_details, verdict, outcome):
    s = snapshot
    review = s["evaluation"]["reviews"]["critic"]
    review.pop("summary")
    review["verdict"] = verdict
    findings = [
        {"severity": "warning", "message": "The supplied tests omit negative inputs."},
        {"severity": "info", "message": "The checked inputs match."},
    ]
    blocking = ["read_count accepts `< 0`.", "The empty-input case can read past the array."]
    if verdict == "reject":
        findings.extend({"severity": "error", "message": message} for message in blocking)
    if has_details:
        review.update(
            summary="The change removes an input check.\n\u202e",
            findings=findings,
        )
    s["row"].update(
        reasons=["review_veto_or_abstention"],
        votes={"critic": verdict},
        evaluation=s["put"](s["evaluation"], "candidate-evaluation", s["proposal_id"]),
    )
    s["row"].pop("benchmark_report")
    s["publish"]()
    response = TestClient(create_app(s["adapter"])).get(f"/api/v1/tasks/{s['task_id']}")
    assert response.status_code == 200, response.text
    task = response.json()
    validate("task", task)
    [critic] = [
        check
        for check in task["result"]["candidates"][0]["checks"]
        if check["name"] == "critic reviewer"
    ]
    expected = {
        "name": "critic reviewer",
        "outcome": outcome,
        "reason": None,
    }
    if has_details:
        expected["review_summary"] = "The change removes an input check."
        if verdict == "reject":
            expected["blocking_findings"] = blocking
        else:
            expected["review_findings"] = findings
    assert critic == expected


@pytest.mark.parametrize("objective", ["runtime", "memory"])
def test_measurement_variability_statistics_and_frozen_limits_are_exposed(snapshot, objective):
    from compiler_optimizer.shared.benchmarking import BenchmarkPlan

    s = snapshot
    plan = BenchmarkPlan(
        schema_version=2, objective=objective, repetitions=7, maximum_relative_mad=0.1
    )
    s["benchmark"]["plan"] = s["put"](json.loads(plan.encode()))
    s["raw"]["cases"]["mixed"]["pairs"] = [s["raw"]["cases"]["mixed"]["pairs"][0]] * 7
    s["benchmark"]["raw"] = s["put"](s["raw"])
    values = s["benchmark"]["analysis"]["cases"]["mixed"]
    values.update(
        baseline_relative_mad=0.025,
        candidate_relative_mad=0.138,
        baseline_median_memory_bytes=1048576,
        candidate_median_memory_bytes=1048576,
        median_relative_gain=0.01,
        wins_above_minimum_gain=1,
        one_sided_sign_p=0.99,
        reasons=["unstable_runtime", "secret/raw-text"],
    )
    if objective == "memory":
        values.update(memory_relative_mad=0.02, runtime_regression_upper_bound=-0.03)
    s["row"]["benchmark_report"] = s["put"](s["benchmark"])
    s["publish"]()
    task = s["adapter"].get_task(s["task_id"])
    validate("task", task)
    measured = task["result"]["candidates"][0]["measurements"][0]
    assert measured["runtime_variability"]["candidate"] == pytest.approx(13.8)
    assert measured["median_memory"]["candidate"] == 1024
    details = measured["benchmark_details"]
    assert details["objective"] == objective
    assert details["maximum_relative_mad"] == 0.1
    assert details["minimum_sample_seconds"] == 0.0005
    assert details["median_gain_lower_bound"] == -0.1
    assert details["reasons"] == ["unstable_runtime"]
    assert details["workload_passed"] is False
    assert details["memory_relative_mad"] == (0.02 if objective == "memory" else None)
    assert "secret/raw-text" not in json.dumps(task)


def test_selected_candidate_and_source_preview(snapshot):
    snapshot["row"].update(state="eligible", reasons=[])
    snapshot["benchmark"]["analysis"]["qualified"] = True
    snapshot["row"]["benchmark_report"] = snapshot["put"](snapshot["benchmark"])
    snapshot["report"].update(
        status="selected",
        selected_proposal_id=snapshot["proposal_id"],
        selected_source=snapshot["candidate_source"],
    )
    snapshot["publish"]()
    task = snapshot["adapter"].get_task(snapshot["task_id"])
    validate("task", task)
    assert task["result"]["outcome"] == "candidate_selected"
    assert task["result"]["runtime"]["candidate"] == 990
    assert "<script>" in task["sources"]["selected"][0]["text"]
    assert task["sources"]["original"] != task["sources"]["selected"]


@pytest.mark.parametrize("change", ["foreign", "wrong_task", "hash", "version"])
def test_nested_evidence_is_registered_verified_and_versioned(snapshot, change):
    row = snapshot["row"]
    if change == "foreign":
        row["correctness_report"] = {
            "key": "sha256/bb/" + "b" * 64,
            "sha256": "b" * 64,
            "size_bytes": 3,
        }
    elif change == "hash":
        (snapshot["root"] / "artifacts" / row["correctness_report"]["sha256"]).write_bytes(b"{}")
    else:
        value = {
            **snapshot["correctness"],
            **({"task_id": str(uuid4())} if change == "wrong_task" else {"schema_version": 9}),
        }
        row["correctness_report"] = snapshot["put"](value)
    snapshot["publish"]()
    with pytest.raises((ContractError, ValueError)):
        Evidence(snapshot["root"], snapshot["task_id"]).candidates(snapshot["report"])


def test_incompatible_environments_and_missing_measurements_stay_unavailable(snapshot):
    raw = snapshot["raw"]
    raw["environment_after"] = {**raw["environment_after"], "cpu_id": 2}
    snapshot["benchmark"]["raw"] = snapshot["put"](raw)
    snapshot["row"]["benchmark_report"] = snapshot["put"](snapshot["benchmark"])
    snapshot["publish"]()
    measured = Evidence(snapshot["root"], snapshot["task_id"]).candidates(snapshot["report"])[0][
        "measurements"
    ][0]
    assert measured["runtime"] is None and measured["peak_memory"] is None
    assert measured["performance_qualified"] is None


def test_zero_is_a_measurement_but_missing_and_nonfinite_values_are_not():
    assert metric({"baseline_x": 0, "candidate_x": 0}, "x", "ms", 1, 2)["baseline"] == 0
    for value in (None, float("nan"), float("inf"), -1, True):
        assert metric({"baseline_x": value, "candidate_x": 1}, "x", "ms", 1, 2) is None


def test_attachment_hash_and_budget_failure(snapshot, monkeypatch):
    http = TestClient(create_app(snapshot["adapter"]))
    url = f"/api/v1/tasks/{snapshot['task_id']}/download"
    reply = http.get(url)
    assert reply.status_code == 200
    assert reply.headers["x-content-sha256"] == hashlib.sha256(reply.content).hexdigest()
    monkeypatch.setattr("compiler_optimizer.web.adapter.BUDGET", 10)
    assert http.get(url).status_code == 413


def test_emulated_measurements_cannot_qualify_performance(snapshot):
    snapshot["raw"]["environment_before"]["native_execution"] = False
    snapshot["raw"]["environment_after"]["native_execution"] = False
    snapshot["benchmark"]["raw"] = snapshot["put"](snapshot["raw"])
    snapshot["row"]["benchmark_report"] = snapshot["put"](snapshot["benchmark"])
    snapshot["publish"]()
    task = snapshot["adapter"].get_task(snapshot["task_id"])
    assert task["execution_mode"] == "emulated"
    assert task["result"]["candidates"][0]["measurements"][0]["performance_qualified"] is False
    snapshot["benchmark"]["analysis"]["qualified"] = True
    snapshot["row"]["benchmark_report"] = snapshot["put"](snapshot["benchmark"])
    snapshot["publish"]()
    with pytest.raises(ValueError, match="qualification"):
        snapshot["adapter"].get_task(snapshot["task_id"])


def test_multiple_workloads_are_not_aggregated_into_selected_summary(snapshot):
    snapshot["row"].update(state="eligible", reasons=[])
    snapshot["raw"]["cases"]["other"] = snapshot["raw"]["cases"]["mixed"]
    snapshot["benchmark"]["analysis"]["cases"]["other"] = {
        **snapshot["benchmark"]["analysis"]["cases"]["mixed"],
        "baseline_median_seconds": 12,
    }
    snapshot["benchmark"]["raw"] = snapshot["put"](snapshot["raw"])
    snapshot["row"]["benchmark_report"] = snapshot["put"](snapshot["benchmark"])
    snapshot["report"].update(
        status="selected",
        selected_proposal_id=snapshot["proposal_id"],
        selected_source=snapshot["candidate_source"],
    )
    snapshot["publish"]()
    task = snapshot["adapter"].get_task(snapshot["task_id"])
    assert task["result"]["runtime"] is None
    assert len(task["result"]["candidates"][0]["measurements"]) == 2


def test_failed_task_exposes_only_diagnostics_and_original_preview(snapshot):
    report = {
        "task_id": snapshot["task_id"],
        "reason": "baseline_rejected",
        "failure": "OUTPUT_MISMATCH",
    }
    result = pb.OptimizationResult(
        task_id=snapshot["task_id"], status="failed", stage="failed", report_json=json.dumps(report)
    )
    snapshot["rpc"].status.return_value = result
    (snapshot["root"] / "result.json").write_text(json.dumps(message_json(result)))
    (snapshot["root"] / "report.json").write_text(json.dumps(report))
    (snapshot["root"] / "selected-source.zip").unlink()
    task = snapshot["adapter"].get_task(snapshot["task_id"])
    validate("task", task)
    assert task["state"] == "rejected" and task["result"] is None
    assert task["checks"][0]["reason"] == "OUTPUT_MISMATCH"
    assert task["sources"]["selected"] is None
    assert task["downloads"] == {"bundle": True, "source": False}


def test_source_preview_size_is_bounded(snapshot):
    large = snapshot["put"](bundle({"main.c": b"x" * (128 * 1024 + 1)}), "source", "large")
    snapshot["publish"]()
    assert Evidence(snapshot["root"], snapshot["task_id"]).sources(large)["selected"] is None


def test_benchmark_compiler_must_match_verified_correctness(snapshot):
    snapshot["benchmark"]["compiler_image"] = "sha256:" + "c" * 64
    snapshot["row"]["benchmark_report"] = snapshot["put"](snapshot["benchmark"])
    snapshot["publish"]()
    with pytest.raises(ContractError, match="correctness context"):
        snapshot["adapter"].get_task(snapshot["task_id"])


def test_baseline_retention_cannot_publish_a_different_registered_source(snapshot):
    snapshot["report"]["selected_source"] = snapshot["candidate_source"]
    snapshot["publish"]()
    http = TestClient(create_app(snapshot["adapter"]))
    url = f"/api/v1/tasks/{snapshot['task_id']}"
    assert http.get(url).status_code == 502
    assert http.get(url + "/download").status_code == 502


def test_activity_uses_verified_receipts_and_redacts_recovery_secrets(snapshot):
    s = snapshot
    identity = "model-v1:bedrock:us.amazon.nova-micro-v1:0"
    receipt = {
        "started_at_ms": 1000,
        "finished_at_ms": 2250,
        "duration_ms": 1250,
        "schema_version": 1,
        "role": "performance",
        "operation": s["proposal_id"],
        "status": "completed",
        "request_sha256": "a" * 64,
        "request": {"sha256": "a" * 64},
        "provenance": {
            "schema_version": 1,
            "role": "PERFORMANCE",
            "backend": identity,
            "request_sha256": "a" * 64,
            "response_sha256": "b" * 64,
        },
    }
    s["put"](receipt, "agent-rpc", s["proposal_id"])
    s["put"](
        {
            "schema_version": 1,
            "role": "memory",
            "operation": s["proposal_id"],
            "status": "failed",
            "error": "FAILED_PRECONDITION",
            "detail": "secret/raw-text",
        },
        "agent-rpc",
        s["proposal_id"],
    )
    s["evaluation"]["recovery"] = {
        "job": {"task_id": s["task_id"], "proposal_id": s["proposal_id"], "job_id": s["job_id"]},
        "attempts": [
            {
                "job_id": s["job_id"],
                "attempt": 1,
                "status": "lease_expired",
                "worker_id": None,
                "started_ms": 1000,
                "finished_ms": 2000,
                "lease_token": "secret/raw-text",
            }
        ],
    }
    s["row"]["evaluation"] = s["put"](s["evaluation"], "candidate-evaluation", s["proposal_id"])
    s["publish"]()
    task = s["adapter"].get_task(s["task_id"])
    validate("task", task)
    assert task["backend"] == "model"
    assert task["backend_identity"] == identity
    assert {a["status"] for a in task["agent_activity"]} == {"completed", "failed"}
    completed = next(a for a in task["agent_activity"] if a["status"] == "completed")
    assert completed["started_at_ms"] == 1000
    assert completed["finished_at_ms"] == 2250
    assert completed["duration_ms"] == 1250
    failed = next(a for a in task["agent_activity"] if a["status"] == "failed")
    assert failed["duration_ms"] is None
    assert task["recovery_events"][0]["status"] == "lease_expired"
    assert "secret/raw-text" not in json.dumps(task)
    assert "lease_token" not in json.dumps(task)
    # A finished task never runs again; reuse the fixture as a different, running task.
    with sqlite3.connect(s["tmp_path"] / "ledger.sqlite3") as db:
        db.execute("DELETE FROM task_views")
    s["rpc"].status.return_value = pb.OptimizationResult(status="running", stage="optimizing")
    s["rpc"].download_activity.side_effect = lambda _id, dest: Path(
        shutil.copytree(s["root"], dest)
    )
    active = s["adapter"].get_task(s["task_id"])
    validate("task", active)
    assert active["agent_activity"] == task["agent_activity"]
    assert active["result"] is None


def test_activity_rejects_mismatched_provenance_and_corruption(snapshot):
    s = snapshot
    ref = s["put"](
        {
            "schema_version": 1,
            "role": "memory",
            "operation": s["proposal_id"],
            "status": "completed",
            "request_sha256": "a" * 64,
            "provenance": {
                "schema_version": 1,
                "role": "PERFORMANCE",
                "backend": "deterministic-v1",
            },
        },
        "agent-rpc",
        s["proposal_id"],
    )
    s["publish"]()
    with pytest.raises(ContractError, match="provenance mismatch"):
        Evidence(s["root"], s["task_id"]).activity()
    (s["root"] / "artifacts" / ref["sha256"]).write_text("{}")
    with pytest.raises(ContractError, match="hash mismatch"):
        Evidence(s["root"], s["task_id"]).activity()


@pytest.mark.parametrize(
    "identities,backend",
    [
        ([], "unavailable"),
        (["model-v1:replay:test"], "replay"),
        (["model-v1:bedrock:test", "deterministic-v1"], "mixed"),
    ],
)
def test_activity_distinguishes_missing_replay_and_mixed_backends(snapshot, identities, backend):
    s = snapshot
    for identity in identities:
        s["put"](
            {
                "schema_version": 1,
                "role": "performance",
                "operation": s["proposal_id"],
                "status": "completed",
                "request_sha256": "a" * 64,
                "request": {"sha256": "a" * 64},
                "provenance": {
                    "schema_version": 1,
                    "role": "PERFORMANCE",
                    "backend": identity,
                    "request_sha256": "a" * 64,
                    "response_sha256": "b" * 64,
                },
            },
            "agent-rpc",
            s["proposal_id"],
        )
    s["publish"]()
    assert Evidence(s["root"], s["task_id"]).activity()["backend"] == backend


def test_live_activity_fetch_checks_catalog_budget_and_hashes(tmp_path):
    from compiler_optimizer.client import OptimizerClient

    client = OptimizerClient(Mock(), timeout=10)
    task_id = str(uuid4())
    data = b'{"schema_version": 1}'
    ref = content_reference(data)
    catalog = pb.TaskArtifacts(task_id=task_id)
    catalog.artifacts.add(kind="agent-rpc", artifact=ref)
    # Large binaries must not be fetched for activity polling.
    catalog.artifacts.add(kind="binary", artifact=pb.ArtifactRef(size_bytes=999999999))
    client.transfer.ListArtifacts.return_value = catalog
    client.transfer.DownloadArtifact.return_value = [pb.ArtifactChunk(offset=0, data=data)]
    path = client.download_activity(task_id, tmp_path / "valid")
    assert (path / "artifacts" / ref.sha256).read_bytes() == data
    assert client.transfer.DownloadArtifact.call_count == 1
    catalog.task_id = str(uuid4())
    with pytest.raises(ContractError, match="another task"):
        client.download_activity(task_id, tmp_path / "wrong-task")
    catalog.task_id = task_id
    catalog.artifacts[0].artifact.size_bytes = 9 * 1024**2
    with pytest.raises(ContractError, match="budget"):
        client.download_activity(task_id, tmp_path / "large")
    catalog.artifacts[0].artifact.CopyFrom(ref)
    client.transfer.DownloadArtifact.return_value = [pb.ArtifactChunk(offset=0, data=b"corrupt")]
    with pytest.raises(ContractError, match="hash mismatch"):
        client.download_activity(task_id, tmp_path / "corrupt")


def test_generated_source_includes_rejected_candidate_without_changing_selected(snapshot):
    s = snapshot
    s["row"]["role"] = "performance"
    s["publish"]()
    task = s["adapter"].get_task(s["task_id"])
    validate("task", task)
    generated = task["sources"]["generated"][0]
    assert generated["proposal_id"] == s["proposal_id"]
    assert generated["role"] == "performance"
    assert generated["state"] == "excluded"
    assert "<script>test</script>" in generated["files"][0]["text"]
    assert task["sources"]["original"] == task["sources"]["selected"]
    assert generated["files"] != task["sources"]["selected"]


def test_generated_source_cannot_preview_another_proposals_artifact(snapshot):
    s = snapshot
    s["row"]["proposal_id"] = str(uuid4())
    s["publish"]()
    sources = Evidence(s["root"], s["task_id"]).sources(candidates=[s["row"]])
    assert sources["generated"][0]["files"] is None
    failed = {"proposal_id": str(uuid4()), "state": "excluded", "role": "memory"}
    sources = Evidence(s["root"], s["task_id"]).sources(candidates=[failed])
    assert sources["generated"][0]["files"] is None


def test_candidate_loop_summary_is_allowlisted_and_bounded(snapshot):
    s = snapshot
    s["report"]["candidate_loop"] = {
        "max_tries": 3,
        "tries_used": 3,
        "stop_reason": "max_tries_reached",
        "raw": "secret",
    }
    s["publish"]()
    task = s["adapter"].get_task(s["task_id"])
    validate("task", task)
    assert task["result"]["candidate_loop"] == {
        "max_tries": 3,
        "tries_used": 3,
        "stop_reason": "max_tries_reached",
    }
    s["report"]["candidate_loop"]["tries_used"] = 4
    s["publish"]()
    from compiler_optimizer.web.adapter import APIError

    with pytest.raises(APIError):
        s["adapter"].get_task(s["task_id"])


def test_generated_source_uses_registered_proposal_owner_when_report_omits_digest(snapshot):
    s = snapshot
    del s["row"]["source_sha256"]
    sources = Evidence(s["root"], s["task_id"]).sources(candidates=[s["row"]])
    assert "<script>test</script>" in sources["generated"][0]["files"][0]["text"]


def test_completed_memory_benchmark_accepts_valid_version_two_plan(snapshot):
    from compiler_optimizer.shared.benchmarking import BenchmarkPlan

    s = snapshot
    s["benchmark"]["plan"] = s["put"](
        json.loads(BenchmarkPlan(schema_version=2, objective="memory", repetitions=7).encode())
    )
    s["raw"]["cases"]["mixed"]["pairs"] = [s["raw"]["cases"]["mixed"]["pairs"][0]] * 7
    s["benchmark"]["raw"] = s["put"](s["raw"])
    s["row"]["benchmark_report"] = s["put"](s["benchmark"])
    s["row"]["role"] = "memory"
    s["publish"]()
    task = s["adapter"].get_task(s["task_id"])
    validate("task", task)
    assert task["state"] == "completed"
    assert task["result"]["candidates"][0]["measurements"][0]["peak_memory"]["repetitions"] == 7


@pytest.mark.parametrize(
    "plan",
    [
        {"schema_version": 3, "repetitions": 7},
        {"schema_version": 2, "repetitions": 7, "objective": "memory"},
    ],
)
def test_unknown_or_incomplete_benchmark_plans_still_fail_closed(snapshot, plan):
    s = snapshot
    s["benchmark"]["plan"] = s["put"](plan)
    s["row"]["benchmark_report"] = s["put"](s["benchmark"])
    s["publish"]()
    with pytest.raises((ValueError, ContractError)):
        s["adapter"].get_task(s["task_id"])


def test_version_two_is_not_accepted_for_unrelated_evidence(snapshot):
    s = snapshot
    ref = s["put"]({"schema_version": 2, "task_id": s["task_id"]})
    s["publish"]()
    with pytest.raises(ValueError, match="unsupported evidence version"):
        Evidence(s["root"], s["task_id"]).read(ref)


@pytest.mark.parametrize(
    "reason,expected",
    [
        ("duplicate_patch_no_progress", "duplicate_patch_no_progress"),
        ("time_budget_exhausted", "time_budget_exhausted"),
        ("no_actionable_progress", "no_actionable_progress"),
        ("recovery_terminal", "recovery_terminal"),
        ("unknown_internal_error", "assessment_failed"),
        ("raw/private/error", "assessment_failed"),
    ],
)
def test_failed_assessment_exposes_known_reason_from_verified_evidence(snapshot, reason, expected):
    row = snapshot["row"]
    row.update(reasons=["assessment_failed"], role="memory")
    row.pop("correctness_report")
    row.pop("benchmark_report")
    row["evaluation"] = snapshot["put"](
        {
            "schema_version": 1,
            "task_id": snapshot["task_id"],
            "proposal_id": snapshot["proposal_id"],
            "reason": reason,
            "attempted": True,
            "message": "private diagnostic text",
        }
    )
    snapshot["publish"]()
    task = snapshot["adapter"].get_task(snapshot["task_id"])
    validate("task", task)
    candidate = task["result"]["candidates"][0]
    assert candidate["reasons"] == [expected]
    assert candidate["checks"] == []
    assert candidate["measurements"] == []
    assert "private diagnostic text" not in json.dumps(task)
    # The persisted report remains untouched; older runs gain the same explanation.
    assert snapshot["row"]["reasons"] == ["assessment_failed"]


def test_specific_assessment_reason_requires_matching_proposal(snapshot):
    row = snapshot["row"]
    row.update(reasons=["assessment_failed"])
    row["evaluation"] = snapshot["put"](
        {
            "schema_version": 1,
            "task_id": snapshot["task_id"],
            "proposal_id": str(uuid4()),
            "reason": "duplicate_patch_no_progress",
        }
    )
    snapshot["publish"]()
    with pytest.raises(ContractError, match="evaluation proposal mismatch"):
        snapshot["adapter"].get_task(snapshot["task_id"])


@pytest.mark.parametrize("version", [None, 1])
@pytest.mark.parametrize(
    "reason,expected",
    [
        ("confirmed_program_crash", "confirmed_program_crash"),
        ("invalid_worker_evidence", "invalid_worker_evidence"),
        ("infrastructure_attempts_exhausted", "infrastructure_attempts_exhausted"),
        ("unknown_internal_failure", "recovery_terminal"),
    ],
)
def test_completed_task_accepts_terminal_recovery_receipt_without_attempt_timeline(
    snapshot, version, reason, expected
):
    s = snapshot
    evaluation = {
        "task_id": s["task_id"],
        "proposal_id": s["proposal_id"],
        "reason": "recovery_terminal",
        "recovery": {
            "schema_version": 1,
            "task_id": s["task_id"],
            "proposal_id": s["proposal_id"],
            "recovery_job_id": str(uuid4()),
            "attempts": 2,
            "reason": reason,
            "blacklist_key": "private/internal/key",
        },
    }
    if version is not None:
        evaluation["schema_version"] = version
    row = s["row"]
    row.update(reasons=["assessment_failed"], role="memory")
    row.pop("correctness_report")
    row.pop("benchmark_report")
    row["evaluation"] = s["put"](evaluation, "candidate-evaluation", s["proposal_id"])
    s["publish"]()
    response = TestClient(create_app(s["adapter"])).get(f"/api/v1/tasks/{s['task_id']}")
    assert response.status_code == 200, response.text
    task = response.json()
    validate("task", task)
    assert task["state"] == "completed"
    assert task["result"]["outcome"] == "baseline_retained"
    assert task["result"]["candidates"][0]["reasons"] == [expected]
    assert task["recovery_events"] == []  # A count cannot supply worker IDs or timestamps.
    assert "private/internal/key" not in response.text


@pytest.mark.parametrize("change", ["task_id", "proposal_id", "attempts"])
def test_terminal_recovery_receipt_rejects_mismatched_identity_or_count(snapshot, change):
    s = snapshot
    record = {
        "schema_version": 1,
        "task_id": s["task_id"],
        "proposal_id": s["proposal_id"],
        "recovery_job_id": str(uuid4()),
        "attempts": 2,
        "reason": "confirmed_program_crash",
    }
    record[change] = -1 if change == "attempts" else str(uuid4())
    s["put"](
        {
            "task_id": s["task_id"],
            "proposal_id": s["proposal_id"],
            "reason": "recovery_terminal",
            "recovery": record,
        },
        "candidate-evaluation",
        s["proposal_id"],
    )
    s["publish"]()
    with pytest.raises(ContractError, match="invalid terminal recovery receipt"):
        Evidence(s["root"], s["task_id"]).activity()


@pytest.mark.parametrize("version,reason", [(None, "unknown_failure"), (2, "recovery_terminal")])
def test_failure_evidence_compatibility_does_not_accept_unknown_formats(snapshot, version, reason):
    record = {
        "task_id": snapshot["task_id"],
        "proposal_id": snapshot["proposal_id"],
        "reason": reason,
    }
    if version is not None:
        record["schema_version"] = version
    ref = snapshot["put"](record)
    snapshot["publish"]()
    with pytest.raises(ValueError, match="unsupported evidence version"):
        Evidence(snapshot["root"], snapshot["task_id"]).read(ref, abstention=True)


def test_finished_task_views_are_built_once_and_served_from_the_ledger(snapshot):
    s = snapshot
    first = s["adapter"].get_task(s["task_id"])
    downloads = s["rpc"].download.call_count
    assert downloads == 1
    # Later reads, including from a new web process, skip the full snapshot download.
    again = Adapter(Settings(ledger=s["tmp_path"] / "ledger.sqlite3"), lambda _: s["rpc"])
    assert again.get_task(s["task_id"]) == first
    assert s["adapter"].get_task(s["task_id"]) == first
    assert s["rpc"].download.call_count == downloads


def test_concurrent_reads_of_a_finishing_task_share_one_build(snapshot):
    import threading
    import time

    s = snapshot
    original = s["rpc"].download.side_effect

    def slow(*args, **kwargs):
        time.sleep(0.3)
        return original(*args, **kwargs)

    s["rpc"].download.side_effect = slow
    views = []
    readers = [
        threading.Thread(target=lambda: views.append(s["adapter"].get_task(s["task_id"])))
        for _ in range(4)
    ]
    for reader in readers:
        reader.start()
    for reader in readers:
        reader.join()
    assert len(views) == 4 and all(v == views[0] for v in views)
    assert s["rpc"].download.call_count == 1


def test_running_task_views_are_never_saved(snapshot):
    s = snapshot
    with sqlite3.connect(s["tmp_path"] / "ledger.sqlite3") as db:
        db.execute("CREATE TABLE IF NOT EXISTS task_views (id TEXT PRIMARY KEY, view TEXT)")
    s["rpc"].status.return_value = pb.OptimizationResult(status="running", stage="optimizing")
    s["rpc"].download_activity.side_effect = lambda _id, dest: Path(
        shutil.copytree(s["root"], dest)
    )
    s["adapter"].get_task(s["task_id"])
    with sqlite3.connect(s["tmp_path"] / "ledger.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM task_views").fetchone()[0] == 0
