"""Allowlisted summaries of verified, task-owned cohort evidence. No raw logs escape."""

import hashlib
import json
import math
import re

from compiler_optimizer.shared.benchmarking import BenchmarkPlan
from compiler_optimizer.shared.manifest import require
from compiler_optimizer.shared.transfer import validate_task_id
from compiler_optimizer.workers.package import unbundle

# Only known machine reasons may replace the generic status in historical reports.
ASSESSMENT_REASONS = {
    "duplicate_patch_no_progress",
    "no_actionable_progress",
    "improvement_found",
    "baseline_invalidated",
    "time_budget_exhausted",
    "call_budget_exhausted",
    "generation_abstained",
    "generation_failed",
    "recovery_terminal",
}

RECOVERY_REASONS = {
    "invalid_worker_evidence",
    "confirmed_program_crash",
    "infrastructure_attempts_exhausted",
    "sandbox_cleanup_unconfirmed",
    "unconfirmed_program_failure",
    "unstable_program_failure",
    "blacklisted_execution_context",
}

EMPTY_CONTEXT = dict.fromkeys(("worker", "hardware", "compiler", "image_digest"))


def label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", value):
        raise ValueError("unsupported evidence label")
    return value


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value < 1e100


def safe_text(value):
    return (
        value if isinstance(value, str) and re.fullmatch(r"[\w .()+:=,@-]{1,200}", value) else None
    )


def review_text(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join("".join(char if char.isprintable() else " " for char in value[:limit]).split())


class Evidence:
    def __init__(self, directory, task_id):
        self.directory, self.task_id = directory, task_id
        catalog = json.loads((directory / "artifacts.json").read_text())
        require(catalog["task_id"] == task_id, "catalog task mismatch")
        self.rows = catalog.get("artifacts", [])
        self.refs = {row["artifact"]["sha256"]: row["artifact"] for row in self.rows}

    def activity(self):
        """Summarize only verified task-owned receipts; never expose raw errors or leases."""
        agents, recovery = [], []
        for row in self.rows:
            if row["kind"] == "agent-rpc":
                receipt = self.read(row["artifact"])
                role, status = receipt.get("role"), receipt.get("status")
                require(
                    role
                    in {
                        "performance",
                        "memory",
                        "architecture",
                        "correctness",
                        "critic",
                        "benchmark",
                    },
                    "invalid agent role",
                )
                require(status in {"completed", "failed"}, "invalid agent status")
                operation = receipt.get("operation")
                require(
                    isinstance(operation, str) and re.fullmatch(r"[a-z0-9:-]{1,200}", operation),
                    "invalid agent operation",
                )
                identity = None
                provenance = receipt.get("provenance")
                if provenance:
                    require(
                        status == "completed"
                        and provenance.get("schema_version") == 1
                        and provenance.get("role", "").lower() == role
                        and provenance.get("request_sha256") == receipt.get("request_sha256")
                        and receipt.get("request", {}).get("sha256")
                        == receipt.get("request_sha256")
                        and re.fullmatch(r"[0-9a-f]{64}", provenance.get("response_sha256", "")),
                        "agent provenance mismatch",
                    )
                    identity = provenance.get("backend")
                    require(
                        isinstance(identity, str)
                        and re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,300}", identity),
                        "invalid backend identity",
                    )
                timing = {}
                for key in ("started_at_ms", "finished_at_ms", "duration_ms"):
                    value = receipt.get(key)
                    require(
                        value is None or type(value) is int and 0 <= value <= 8640000000000000,
                        "invalid agent timing",
                    )
                    timing[key] = value
                agents.append(
                    {
                        **timing,
                        "role": role,
                        "operation_id": operation,
                        "status": status,
                        "backend_identity": identity,
                        "error": label(receipt["error"]) if receipt.get("error") else None,
                    }
                )
            elif row["kind"] == "candidate-evaluation":
                evaluation = self.read(row["artifact"], abstention=True)
                proposal = evaluation.get("proposal_id")
                validate_task_id(proposal)
                require(row["owner_id"] == proposal, "activity proposal mismatch")
                record = evaluation.get("recovery") or {}
                job = record.get("job") or {}
                if job:
                    require(
                        job.get("task_id") == self.task_id and job.get("proposal_id") == proposal,
                        "recovery task mismatch",
                    )
                    validate_task_id(job.get("job_id"))
                attempts = record.get("attempts", [])
                if type(attempts) is int:
                    # Terminal recovery receipts contain a count, not an attempt timeline.
                    require(
                        evaluation.get("reason") == "recovery_terminal"
                        and record.get("schema_version") == 1
                        and record.get("task_id") == self.task_id
                        and record.get("proposal_id") == proposal
                        and 0 < attempts <= 10000,
                        "invalid terminal recovery receipt",
                    )
                    validate_task_id(record.get("recovery_job_id"))
                    label(record.get("reason"))
                    continue
                require(isinstance(attempts, list), "invalid recovery attempts")
                for attempt in attempts:
                    require(attempt.get("job_id") == job.get("job_id"), "recovery job mismatch")
                    count = attempt.get("attempt")
                    require(type(count) is int and 0 < count <= 10000, "invalid recovery attempt")
                    worker = attempt.get("worker_id")
                    if worker:
                        validate_task_id(worker)

                    def timestamp(key, attempt=attempt):
                        value = attempt.get(key)
                        require(
                            value is None or type(value) is int and 0 <= value <= 8640000000000000,
                            "invalid event time",
                        )
                        return value

                    recovery.append(
                        {
                            "proposal_id": proposal,
                            "job_id": job["job_id"],
                            "attempt": count,
                            "status": label(attempt["status"]),
                            "worker_id": worker,
                            "started_at_ms": timestamp("started_ms"),
                            "finished_at_ms": timestamp("finished_ms"),
                        }
                    )
        agents.sort(key=lambda r: (r["role"], r["operation_id"]))
        recovery.sort(key=lambda r: (r["started_at_ms"] or 0, r["proposal_id"], r["attempt"]))
        identities = sorted({r["backend_identity"] for r in agents if r["backend_identity"]})

        def category(identity):
            if identity.startswith("model-v1:replay:") or identity == "replay-v1":
                return "replay"
            if identity.startswith("model-v1:"):
                return "model"
            return "deterministic" if identity == "deterministic-v1" else "unavailable"

        categories = {category(identity) for identity in identities}
        backend = (
            next(iter(categories))
            if len(categories) == 1
            else "mixed"
            if categories
            else "unavailable"
        )
        return {
            "backend": backend,
            "backend_identity": ", ".join(identities) or None,
            "agent_activity": agents,
            "recovery_events": recovery,
        }

    def read(self, ref, *, document=True, abstention=False, versions=(1,)):
        digest = ref.get("sha256")
        require(
            isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest),
            "invalid evidence digest",
        )
        owned = self.refs.get(digest)
        require(
            owned is not None
            and owned["key"] == ref["key"]
            and int(owned["size_bytes"]) == int(ref["size_bytes"]),
            "unregistered evidence reference",
        )
        require(
            int(ref["size_bytes"]) <= (64 * 1024**2 if document else 12 * 1024**2),
            "evidence summary budget exceeded",
        )
        data = (self.directory / "artifacts" / digest).read_bytes()
        require(
            len(data) == int(ref["size_bytes"]) and hashlib.sha256(data).hexdigest() == digest,
            "evidence hash mismatch",
        )
        if not document:
            return data
        result = json.loads(data)
        supported_abstention = (
            abstention
            and isinstance(result, dict)
            and "schema_version" not in result
            and result.get("reason")
            in {
                "generation_abstained",
                "generation_failed",
                "assessment_failed",
                "recovery_terminal",
            }
        )
        if not isinstance(result, dict) or (
            result.get("schema_version") not in versions and not supported_abstention
        ):
            raise ValueError("unsupported evidence version")
        if "task_id" in result:
            require(result["task_id"] == self.task_id, "evidence task mismatch")
        return result

    def sources(self, selected_ref=None, candidates=()):
        originals = [
            r["artifact"] for r in self.rows if r["kind"] == "source" and r["owner_id"] == "task"
        ]
        require(len(originals) <= 1, "ambiguous original source")
        original = originals[0] if originals else None

        def preview(ref):
            if ref is None:
                return None
            files = unbundle(self.read(ref, document=False))
            if sum(map(len, files.values())) > 128 * 1024:
                return None
            try:
                return [
                    {"name": name, "text": data.decode("utf-8")}
                    for name, data in sorted(files.items())
                ]
            except UnicodeError:
                return None

        generated = []
        require(
            isinstance(candidates, (list, tuple)) and len(candidates) <= 100, "invalid candidates"
        )
        for candidate in candidates:
            proposal = candidate["proposal_id"]
            validate_task_id(proposal)
            matches = [
                row["artifact"]
                for row in self.rows
                if row["kind"] == "source"
                and row["owner_id"] == proposal
                and (
                    not candidate.get("source_sha256")
                    or row["artifact"]["sha256"] == candidate["source_sha256"]
                )
            ]
            require(len(matches) <= 1, "ambiguous generated source")
            generated.append(
                {
                    "proposal_id": proposal,
                    "role": candidate.get("role")
                    if candidate.get("role") in {"performance", "memory", "architecture"}
                    else None,
                    "state": label(candidate["state"]),
                    "files": preview(matches[0]) if matches else None,
                }
            )
        return {
            "original": preview(original),
            "selected": preview(selected_ref),
            "generated": generated,
        }

    def candidates(self, report):
        result = []
        rows = report.get("candidates", [])
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError("invalid candidates")
        for row in rows:
            validate_task_id(row["proposal_id"])
            if not isinstance(row.get("reasons"), list):
                raise ValueError("unsupported candidate reasons")
            item = {
                "proposal_id": row["proposal_id"],
                "state": label(row["state"]),
                "reasons": [label(r) for r in row["reasons"]],
                "checks": [],
                "measurements": [],
            }
            if row.get("role") in {"performance", "memory", "architecture"}:
                item["role"] = row["role"]
            if row.get("correctness_report"):
                correctness = self.read(row["correctness_report"])
                require(
                    correctness.get("proposal_id") == row["proposal_id"]
                    and correctness.get("candidate_source_sha256") == row.get("source_sha256"),
                    "correctness proposal mismatch",
                )
                item["checks"] += checks(correctness)
            evaluation = (
                self.read(row["evaluation"], abstention=True) if row.get("evaluation") else {}
            )
            if evaluation:
                require(
                    evaluation.get("proposal_id") == row["proposal_id"],
                    "evaluation proposal mismatch",
                )
                if (
                    item["reasons"] in (["assessment_failed"], ["generation_failed"])
                    and evaluation.get("reason") in ASSESSMENT_REASONS
                ):
                    item["reasons"] = [evaluation["reason"]]
                if item["reasons"] == ["recovery_terminal"] and evaluation.get("recovery"):
                    receipt = evaluation["recovery"]
                    require(
                        isinstance(receipt, dict)
                        and receipt.get("schema_version") == 1
                        and receipt.get("task_id") == self.task_id
                        and receipt.get("proposal_id") == row["proposal_id"]
                        and type(receipt.get("attempts")) is int
                        and 0 < receipt["attempts"] <= 10000,
                        "invalid terminal recovery receipt",
                    )
                    validate_task_id(receipt.get("recovery_job_id"))
                    reason = receipt.get("reason")
                    if isinstance(reason, str) and reason in RECOVERY_REASONS:
                        item["reasons"] = [reason]
                for role, review in evaluation.get("reviews", {}).items():
                    if role not in {"correctness", "critic"}:
                        continue
                    require(
                        review.get("task_id") == self.task_id
                        and review.get("proposal_id") == row["proposal_id"],
                        "review belongs to another task or proposal",
                    )
                    if review.get("schema_version") != 1:
                        raise ValueError("unsupported review")
                    verdict = {
                        "approve": "approved",
                        "reject": "rejected",
                        "abstain": "abstained",
                    }.get(review.get("verdict"))
                    if verdict is None:
                        raise ValueError("unsupported verdict")
                    if role in row.get("votes", {}):
                        require(row["votes"][role] == review["verdict"], "review verdict mismatch")
                    check = {"name": role + " reviewer", "outcome": verdict, "reason": None}
                    if role == "critic" and verdict in ("rejected", "abstained"):
                        summary = review_text(review.get("summary"), 4096)
                        if summary:
                            check["review_summary"] = summary
                        findings = review.get("findings")
                        if isinstance(findings, list):
                            severities = (
                                ("error",)
                                if verdict == "rejected"
                                else ("error", "warning", "info")
                            )
                            messages = [
                                {"severity": finding["severity"], "message": message}
                                for finding in findings[:64]
                                if isinstance(finding, dict)
                                and finding.get("severity") in severities
                                and (message := review_text(finding.get("message"), 2048))
                            ]
                            if messages:
                                if verdict == "rejected":
                                    check["blocking_findings"] = [
                                        item["message"] for item in messages
                                    ]
                                else:
                                    check["review_findings"] = messages
                    item["checks"].append(check)
            if row.get("benchmark_report"):
                benchmark = self.read(row["benchmark_report"])
                require(
                    benchmark.get("candidate_source_sha256") == row.get("source_sha256")
                    and benchmark.get("job_id") == row.get("verification_job_id"),
                    "benchmark proposal mismatch",
                )
                require(
                    row.get("correctness_report")
                    and benchmark.get("correctness_sha256") == row["correctness_report"]["sha256"]
                    and benchmark.get("compiler_image") == correctness.get("compiler_image"),
                    "benchmark differs from verified correctness context",
                )
                item["measurements"] = self.measurements(benchmark, evaluation)
            result.append(item)
        if report.get("status") == "retained_baseline":
            originals = [
                r["artifact"]
                for r in self.rows
                if r["kind"] == "source" and r["owner_id"] == "task"
            ]
            require(
                len(originals) == 1
                and report["selected_source"]["sha256"] == originals[0]["sha256"],
                "retained source differs from original",
            )
        elif report.get("status") == "selected":
            selected = next(
                (r for r in rows if r["proposal_id"] == report.get("selected_proposal_id")), {}
            )
            require(
                selected.get("state") in {"eligible", "selected"}
                and selected.get("source_sha256") == report["selected_source"]["sha256"],
                "selected proposal does not match source",
            )
        return result

    def measurements(self, benchmark, evaluation):
        raw = self.read(benchmark["raw"]) if benchmark.get("raw") else {}
        plan = self.read(benchmark["plan"], versions=(1, 2)) if benchmark.get("plan") else {}
        if plan.get("schema_version") == 2:
            BenchmarkPlan.parse(plan)
        before, after = raw.get("environment_before") or {}, raw.get("environment_after") or {}
        identity = (
            "execution_target",
            "engine_architecture",
            "cpu_model",
            "engine_id",
            "cpu_id",
            "cpu_features_sha256",
            "boot_id",
            "native_execution",
            "native_amd64",
            "execution_profile",
        )
        comparable = bool(before) and all(before.get(k) == after.get(k) for k in identity)
        native = before.get("native_execution")
        if native is None and before.get("native_amd64") is True:
            native = True  # Legacy task-scoped x86 benchmark environment field.
        mode = "native" if native is True else "emulated" if native is False else "unavailable"
        compiler = benchmark.get("compiler") or {}
        if before.get("execution_target") and before["execution_target"] != compiler.get("target"):
            comparable = False
        context = {
            **EMPTY_CONTEXT,
            "hardware": safe_text(before.get("cpu_model")),
            "compiler": safe_text(
                " ".join(str(compiler.get(k, "")) for k in ("executable", "version"))
            ),
            "image_digest": safe_text(benchmark.get("compiler_image")),
        }
        worker = ((evaluation.get("recovery") or {}).get("job") or {}).get("worker_id")
        if worker:
            try:
                validate_task_id(worker)
                context["worker"] = worker
            except ValueError:
                pass
        analysis = benchmark.get("analysis") or {}
        qualified = analysis.get("qualified")
        if type(qualified) is not bool:
            qualified = None
        if qualified and (mode != "native" or not comparable):
            raise ValueError("incompatible performance qualification")
        result = []
        for workload, values in analysis.get("cases", {}).items():
            label(workload)
            workload_evidence = raw.get("cases", {}).get(workload, {})
            pairs = workload_evidence.get("pairs", [])
            shape = workload_evidence.get("shape")
            repetitions = len(pairs) if pairs else None
            valid = (
                comparable
                and raw.get("status") == "completed"
                and repetitions
                and type(plan.get("repetitions")) is int
                and repetitions == plan.get("repetitions")
            )
            for pair in pairs:
                for role in ("baseline", "candidate"):
                    sample = pair.get("samples", {}).get(role, {})
                    valid = (
                        valid
                        and sample.get("output_valid") is True
                        and sample.get("returncode") == 0
                        and not sample.get("failure")
                        and sample.get("build_profile") == "normal"
                    )
            if qualified and not valid:
                raise ValueError("qualified measurement lacks comparable observations")
            runtime = metric(values, "median_seconds", "ms", 1000, repetitions) if valid else None
            memory = (
                metric(values, "peak_memory_bytes", "KiB", 1 / 1024, repetitions) if valid else None
            )
            lower = values.get("median_gain_lower_bound")
            alpha = values.get("per_case_alpha")
            if runtime and type(lower) in (int, float) and math.isfinite(lower) and number(alpha):
                runtime["uncertainty"] = (
                    f"Backend one-sided median relative-gain lower bound: {lower:.6g}; "
                    f"per-case alpha: {alpha:.6g}"
                )
            target = compiler.get("target")
            if target not in {"linux-aarch64", "linux-x86_64"}:
                target = None
            result.append(
                {
                    "workload": workload,
                    **(
                        {"workload_shape": " ".join(shape.split())[:240]}
                        if isinstance(shape, str)
                        else {}
                    ),
                    "runtime": runtime,
                    "peak_memory": memory,
                    "runtime_variability": metric(values, "relative_mad", "%", 100, repetitions)
                    if valid
                    else None,
                    "median_memory": metric(
                        values, "median_memory_bytes", "KiB", 1 / 1024, repetitions
                    )
                    if valid
                    else None,
                    "performance_qualified": qualified if comparable else None,
                    "context": context,
                    "execution_mode": mode,
                    "target": target,
                }
            )
            if valid:
                known_reasons = {
                    "unstable_runtime",
                    "unstable_memory",
                    "samples_too_short",
                    "memory_regression",
                    "runtime_regression",
                    "no_reliable_improvement",
                    "environment_changed",
                    "emulated_worker",
                }
                case_reasons = values.get("reasons")
                reasons = (
                    [
                        reason
                        for reason in case_reasons
                        if isinstance(reason, str) and reason in known_reasons
                    ]
                    if isinstance(case_reasons, list)
                    else []
                )
                global_reasons = analysis.get("reasons")
                if isinstance(global_reasons, list):
                    reasons += [
                        reason
                        for reason in global_reasons
                        if isinstance(reason, str)
                        and reason in known_reasons
                        and reason not in reasons
                    ]
                details = {
                    "objective": plan.get("objective", "runtime")
                    if plan.get("objective", "runtime") in {"runtime", "memory"}
                    else "runtime",
                    "workload_passed": not case_reasons and not reasons
                    if isinstance(case_reasons, list)
                    else None,
                    "reasons": reasons,
                }
                for key in (
                    "median_relative_gain",
                    "median_gain_lower_bound",
                    "runtime_regression_upper_bound",
                ):
                    value = values.get(key)
                    details[key] = (
                        value
                        if type(value) in (int, float)
                        and math.isfinite(value)
                        and abs(value) < 1e100
                        else None
                    )
                for key in ("one_sided_sign_p", "per_case_alpha", "memory_relative_mad"):
                    value = values.get(key)
                    details[key] = (
                        value
                        if number(value) and (value <= 1 or key == "memory_relative_mad")
                        else None
                    )
                wins = values.get("wins_above_minimum_gain")
                details["wins_above_minimum_gain"] = (
                    wins if type(wins) is int and 0 <= wins <= repetitions else None
                )
                for key in (
                    "maximum_relative_mad",
                    "minimum_relative_improvement",
                    "minimum_sample_seconds",
                    "maximum_memory_regression",
                    "maximum_runtime_regression",
                ):
                    value = plan.get(key)
                    details[key] = value if number(value) else None
                result[-1]["benchmark_details"] = details
        return result


def metric(values, suffix, unit, factor, repetitions):
    baseline, candidate = (values.get(role + "_" + suffix) for role in ("baseline", "candidate"))
    if not number(baseline) or not number(candidate):
        return None
    return {
        "baseline": baseline * factor,
        "candidate": candidate * factor,
        "unit": unit,
        "repetitions": repetitions,
        "uncertainty": None,
    }


def checks(report):
    result = []
    for check in report.get("checks", []):
        phase = check.get("phase")
        if phase not in {"differential", "sanitizer"} or type(check.get("passed")) is not bool:
            continue
        name = phase + ": " + label(check["test_id"])
        if phase == "differential":
            name += " (" + label(check.get("kind", "unavailable")) + ")"
        elif report.get("sanitizer"):
            name += " (" + label(report["sanitizer"]) + ")"
        result.append(
            {"name": name, "outcome": "passed" if check["passed"] else "failed", "reason": None}
        )
    return result
