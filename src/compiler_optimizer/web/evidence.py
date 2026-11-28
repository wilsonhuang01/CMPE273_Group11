"""Allowlisted summaries of verified, task-owned cohort evidence. No raw logs escape."""

import hashlib
import json
import math
import re

from compiler_optimizer.shared.manifest import require
from compiler_optimizer.shared.transfer import validate_task_id
from compiler_optimizer.workers.package import unbundle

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


class Evidence:
    def __init__(self, directory, task_id):
        self.directory, self.task_id = directory, task_id
        catalog = json.loads((directory / "artifacts.json").read_text())
        require(catalog["task_id"] == task_id, "catalog task mismatch")
        self.rows = catalog.get("artifacts", [])
        self.refs = {row["artifact"]["sha256"]: row["artifact"] for row in self.rows}

    def read(self, ref, *, document=True, abstention=False):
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
            and result.get("reason") in {"generation_abstained", "generation_failed"}
        )
        if not isinstance(result, dict) or (
            result.get("schema_version") != 1 and not supported_abstention
        ):
            raise ValueError("unsupported evidence version")
        if "task_id" in result:
            require(result["task_id"] == self.task_id, "evidence task mismatch")
        return result

    def sources(self, selected_ref=None):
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

        return {"original": preview(original), "selected": preview(selected_ref)}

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
                    item["checks"].append(
                        {"name": role + " reviewer", "outcome": verdict, "reason": None}
                    )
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
        plan = self.read(benchmark["plan"]) if benchmark.get("plan") else {}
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
            pairs = raw.get("cases", {}).get(workload, {}).get("pairs", [])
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
                    "runtime": runtime,
                    "peak_memory": memory,
                    "performance_qualified": qualified if comparable else None,
                    "context": context,
                    "execution_mode": mode,
                    "target": target,
                }
            )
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
