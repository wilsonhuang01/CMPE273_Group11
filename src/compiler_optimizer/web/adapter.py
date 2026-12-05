"""RPC-only optimizer access and durable, environment-bound submission identities."""

import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import grpc
from google.protobuf.json_format import ParseDict

from compiler_optimizer.client import OptimizerClient, client_channel, message_json, prepare_upload
from compiler_optimizer.shared.manifest import ContractError
from compiler_optimizer.shared.strictness import PRESETS, validate_policy_request
from compiler_optimizer.shared.transfer import MAX_PACKAGE_BYTES, validate_task_id
from compiler_optimizer.shared.v1 import contracts_pb2 as pb
from compiler_optimizer.web.evidence import EMPTY_CONTEXT, Evidence, label
from compiler_optimizer.workers.package import (
    MAX_CONTENT_BYTES,
    package_from_files,
    read_package,
    unbundle,
)

ROOT = Path(__file__).resolve().parents[3]
BUDGET = 512 * 1024**2
EXAMPLES = {
    "sum-array": (
        "Integer array sum (C17)",
        "Read a count from 0 to 200,000 followed by that many integers "
        "from -1,000,000 to 1,000,000; print their sum.",
    ),
    "dot-product": (
        "Vector dot product (C17)",
        "Read a count from 0 to 200,000 followed by that many integer pairs "
        "from -1,000,000 to 1,000,000; print the sum of their products.",
    ),
    "array-stats": (
        "Array minimum, maximum and sum (C17)",
        "Read a count from 1 to 200,000 followed by that many integers "
        "from -1,000,000 to 1,000,000; print the minimum, maximum and sum.",
    ),
    "matrix-multiply": (
        "Square matrix multiplication (C17)",
        "Read a size from 1 to 128 followed by two square matrices with entries "
        "from -1,000 to 1,000; print their matrix product.",
    ),
    "prefix-sum": (
        "Prefix sums (C17)",
        "Read 1 to 128,000 integers in [-1,000,000, 1,000,000]; print each running total.",
    ),
    "histogram": (
        "Digit histogram (C17)",
        "Read a count from 0 to 200,000 and that many digits (0 to 9); print the "
        "frequency of each digit in order.",
    ),
    "insertion-sort": (
        "Insertion sort (C17)",
        "Read 1 to 8,192 integers in [-1,000,000, 1,000,000]; print them in ascending order.",
    ),
    "linear-search": (
        "First matching index (C17)",
        "Read a count from 0 to 200,000, a search value, then that many integers; values "
        "are in [-1,000,000, 1,000,000]. Print the first zero-based matching index, or "
        "-1.",
    ),
    "convolution": (
        "Integer convolution (C17)",
        "Read a length from 1 to 1,024 followed by two sequences of that length with "
        "entries in [-1,000, 1,000]; print their full discrete convolution.",
    ),
    "sum-array-slow": (
        "Array sum — intentionally inefficient (C17)",
        "Correct but intentionally inefficient: read 0 to 16,384 integers in [-1,000,000, "
        "1,000,000]. Unnecessarily bubble-sort the array before printing its sum; "
        "quadratic work replaces a simple linear sum.",
    ),
    "prefix-sum-slow": (
        "Prefix sums — intentionally inefficient (C17)",
        "Correct but intentionally inefficient: read 0 to 16,384 integers in "
        "[-1,000,000, 1,000,000]. Recompute each running total from scratch, "
        "using quadratic work instead of a linear pass.",
    ),
    "distinct-count-slow": (
        "Distinct count — intentionally inefficient (C17)",
        "Correct but intentionally inefficient: read 0 to 16,384 integers in "
        "[-1,000,000, 1,000,000]. Count distinct values by comparing every value "
        "with all earlier entries, using quadratic work. Sorting and scanning would "
        "reduce this to O(n log n).",
    ),
    "inversion-count-slow": (
        "Inversion count — intentionally inefficient (C17)",
        "Correct but intentionally inefficient: read 0 to 16,384 integers in "
        "[-1,000,000, 1,000,000]. Count pairs i < j with value[i] > value[j] "
        "by testing every pair in O(n squared) time. Equal values do not count. "
        "Merge-sort-based counting would take O(n log n).",
    ),
    "sum-array-unused-variables": (
        "Array sum with unused variables (C17)",
        "Read a count from 0 to 200,000 followed by that many integers in "
        "[-1,000,000, 1,000,000]. Print their sum. The program also computes "
        "the sum of magnitudes and counts zeros, and neither statistic affects the output.",
    ),
    "count-negatives-reparsed": (
        "Negative count with redundant parsing (C17)",
        "Read a count from 0 to 200,000 followed by that many integers in "
        "[-1,000,000, 1,000,000]. Print the number of negative values. The program "
        "converts each parsed integer to decimal text and back before checking its sign.",
    ),
}
PACKAGE_TTL = 24 * 60 * 60
PACKAGE_CAPACITY = 128 * 1024**2


class APIError(Exception):
    def __init__(self, status, code, *, retryable=False):
        self.status, self.code, self.retryable = status, code, retryable


def identifier(value):
    try:
        validate_task_id(value)
    except (ValueError, ContractError):
        raise APIError(400, "invalid_request") from None
    return value


@dataclass(frozen=True)
class Settings:
    endpoint: str = "127.0.0.1:50052"
    tls: bool = False
    ca: str | None = None
    token_env: str | None = None
    ledger: Path = Path("var/website-demo/web/ledger.sqlite3")
    capability: Path | None = None
    example: Path = ROOT / "examples/sum-array"

    @classmethod
    def from_env(cls):
        tls = os.getenv("WEB_OPTIMIZER_TLS", "false").lower()
        if tls not in {"true", "false"}:
            raise ValueError("WEB_OPTIMIZER_TLS must be true or false")
        return cls(
            endpoint=os.getenv("WEB_OPTIMIZER_ENDPOINT", "127.0.0.1:50052"),
            tls=tls == "true",
            ca=os.getenv("WEB_OPTIMIZER_CA"),
            token_env=os.getenv("WEB_OPTIMIZER_TOKEN_ENV"),
            ledger=Path(os.getenv("WEB_LEDGER", "var/website-demo/web/ledger.sqlite3")),
            capability=Path(os.environ["WEB_CAPABILITY_FILE"])
            if os.getenv("WEB_CAPABILITY_FILE")
            else None,
            # Installed images ship the examples outside the source tree.
            example=Path(os.getenv("WEB_EXAMPLES_DIRECTORY", ROOT / "examples")) / "sum-array",
        )


class Adapter:
    def __init__(self, settings, client_factory=None):
        self.settings = settings
        self.client_factory = client_factory
        # Secret values are never written to the ledger or included in environment identity.
        self.environment = json.dumps(
            [settings.endpoint, settings.tls, settings.ca, settings.token_env], sort_keys=True
        )
        self._task_locks = {}
        self._task_locks_guard = threading.Lock()

    @contextmanager
    def database(self):
        try:
            self.settings.ledger.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with sqlite3.connect(self.settings.ledger, timeout=10) as db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS requests "
                    "(id TEXT PRIMARY KEY, environment TEXT, body TEXT, "
                    "header TEXT, package BLOB)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS environment (id INTEGER PRIMARY KEY, "
                    "identity TEXT NOT NULL)"
                )
                db.execute(
                    "CREATE TABLE IF NOT EXISTS packages (id TEXT PRIMARY KEY, "
                    "upload_sha TEXT NOT NULL, package_sha TEXT NOT NULL, "
                    "receipt TEXT NOT NULL, data BLOB, created REAL NOT NULL)"
                )
                # A finished task's view never changes, and building it means downloading
                # and verifying the whole evidence snapshot (tens of MB, tens of seconds).
                db.execute(
                    "CREATE TABLE IF NOT EXISTS task_views (id TEXT PRIMARY KEY, "
                    "view TEXT NOT NULL)"
                )
                db.execute("INSERT OR IGNORE INTO environment VALUES (1, ?)", (self.environment,))
                if (
                    db.execute("SELECT identity FROM environment WHERE id=1").fetchone()[0]
                    != self.environment
                ):
                    raise APIError(503, "backend_unavailable", retryable=True)
                db.commit()
                yield db
        except (sqlite3.Error, OSError):
            raise APIError(503, "backend_unavailable", retryable=True) from None

    @contextmanager
    def client(self, timeout):
        if self.client_factory:
            yield self.client_factory(timeout)
            return
        token = os.environ.get(self.settings.token_env, "") if self.settings.token_env else ""
        if self.settings.token_env and not token:
            raise APIError(503, "backend_unavailable", retryable=True)
        try:
            channel = client_channel(
                self.settings.endpoint, tls=self.settings.tls, ca=self.settings.ca, token=token
            )
        except (OSError, ValueError, ContractError):
            raise APIError(503, "backend_unavailable", retryable=True) from None
        with channel:
            yield OptimizerClient(
                channel, token=token, timeout=timeout, status_timeout=min(10, timeout)
            )

    def capability(self):
        try:
            record = json.loads(self.settings.capability.read_text())
            target = record["native_capability"]["target"]
            valid = (
                record["configuration"]["coordinator_endpoint"] == self.settings.endpoint
                and record["configuration"]["tls"] == self.settings.tls
                and record["readiness"]["response"]["execution_enabled"] is True
                and record["readiness"]["response"]["infrastructure_ready"] is True
                and record["native_capability"]["native_execution"] is True
                and record["native_capability"]["compiler"]["language"] == "c17"
                and target in {"linux-aarch64", "linux-x86_64"}
            )
            return target if valid else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def example_path(self, example_id):
        if example_id not in EXAMPLES:
            raise APIError(404, "example_not_found")
        if example_id == "sum-array":
            return self.settings.example
        return self.settings.example.parent / example_id

    def list_examples(self):
        with self.database():
            pass
        target = self.capability()
        with self.client(10) as client:
            # A known NOT_FOUND proves transport/auth availability, not execution capability.
            try:
                client.status("ffffffff-ffff-4fff-8fff-ffffffffffff")
            except grpc.RpcError as error:
                if error.code() != grpc.StatusCode.NOT_FOUND:
                    raise
        examples = []
        for example_id, (title, description) in EXAMPLES.items():
            package = read_package(self.example_path(example_id))
            examples.append(
                {
                    "id": example_id,
                    "label": title,
                    "language": "c17",
                    "description": description,
                    "example_sha256": hashlib.sha256(package.package_bundle).hexdigest(),
                    "sources": [
                        {"name": n, "text": b.decode("utf-8")}
                        for n, b in sorted(package.sources.items())
                    ],
                    "target": target,
                    "ready": target is not None,
                    "unavailable_reason": None
                    if target
                    else "Native capability evidence is required.",
                    "backend": "unavailable",
                    "performance_qualified": False,
                }
            )
        return {
            "schema_version": 1,
            "examples": examples,
        }

    def submit(self, body):
        identifier(body["request_id"])
        try:
            if "strictness_criteria" in body and body.get("strictness_policy") != "custom":
                raise ContractError("custom criteria require the custom policy")
            validate_policy_request(
                body.get("strictness_policy", ""), body.get("strictness_criteria")
            )
        except ContractError:
            raise APIError(400, "invalid_request") from None
        if "package_reference" not in body and body["example_id"] not in EXAMPLES:
            raise APIError(404, "example_not_found")
        encoded = json.dumps(body, sort_keys=True)
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE packages SET data=NULL WHERE created < ?", (time.time() - PACKAGE_TTL,)
            )
            row = db.execute(
                "SELECT environment, body, header, package FROM requests WHERE id=?",
                (body["request_id"],),
            ).fetchone()
            if row:
                if row[:2] != (self.environment, encoded):
                    raise APIError(409, "idempotency_conflict")
                header = ParseDict(json.loads(row[2]), pb.PackageUploadHeader())
                data = row[3]
            else:
                if body["target"] != self.capability() or self.capability() is None:
                    raise APIError(409, "unsupported_target")
                if "package_reference" in body:
                    identifier(body["package_reference"])
                    uploaded = db.execute(
                        "SELECT package_sha, data FROM packages WHERE id=?",
                        (body["package_reference"],),
                    ).fetchone()
                    if not uploaded or uploaded[1] is None:
                        # Commit lazy payload cleanup, while retaining all identity bindings.
                        db.commit()
                        raise APIError(409, "package_unavailable")
                    if uploaded[0] != body["package_sha256"]:
                        raise APIError(409, "idempotency_conflict")
                    package = package_from_files(unbundle(uploaded[1]))
                else:
                    package = read_package(self.example_path(body["example_id"]))
                data = package.package_bundle
                digest = body.get("package_sha256", body.get("example_sha256"))
                if hashlib.sha256(data).hexdigest() != digest:
                    raise APIError(409, "idempotency_conflict")
                with tempfile.TemporaryDirectory() as temp:
                    header = prepare_upload(
                        package,
                        Path(temp) / "request.json",
                        body["target"],
                        strictness_policy=body.get("strictness_policy", ""),
                        custom_criteria=body.get("strictness_criteria"),
                    )
                header.meta.task_id = body["request_id"]
                header.website_task = True
                db.execute(
                    "INSERT INTO requests VALUES (?, ?, ?, ?, ?)",
                    (
                        body["request_id"],
                        self.environment,
                        encoded,
                        json.dumps(message_json(header)),
                        data,
                    ),
                )
            db.commit()  # Must reach durable storage before any network upload.
        # Leave room for gRPC deadline rounding at the server's strict 120s limit.
        with self.client(119) as client:
            client.submit(header, data)
        return {
            "schema_version": 1,
            "request_id": body["request_id"],
            "task_id": body["request_id"],
            "status_url": "/api/v1/tasks/" + body["request_id"],
        }

    def upload_package(self, upload_id, upload_sha, data):
        identifier(upload_id)
        if len(data) > MAX_PACKAGE_BYTES:
            raise APIError(413, "invalid_request")
        if hashlib.sha256(data).hexdigest() != upload_sha:
            raise APIError(400, "invalid_request")
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE packages SET data=NULL WHERE created < ?", (time.time() - PACKAGE_TTL,)
            )
            row = db.execute(
                "SELECT upload_sha, receipt, data FROM packages WHERE id=?", (upload_id,)
            ).fetchone()
            if row and row[0] != upload_sha:
                db.commit()
                raise APIError(409, "idempotency_conflict")
            if row and row[2] is not None:
                receipt = json.loads(row[1])
                package = package_from_files(unbundle(row[2]))
                if hashlib.sha256(package.package_bundle).hexdigest() != receipt["package_sha256"]:
                    raise ContractError("package snapshot hash mismatch")
                receipt["sources"] = package_preview(package)
                return receipt
            try:
                # Reuse the bounded ZIP reader: no extraction, directories, links,
                # compression, duplicate entries or traversal paths are accepted.
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    if sum(e.file_size for e in archive.infolist()) > MAX_CONTENT_BYTES:
                        raise APIError(413, "invalid_request")
                    for entry in archive.infolist():
                        if not entry.filename.isascii() and not entry.flag_bits & 0x800:
                            raise ValueError("non-UTF8 archive name")
                files = unbundle(data)
                for name, contents in files.items():
                    name.encode("utf-8")
                    contents.decode("utf-8")
                package = package_from_files(files)
            except (ValueError, UnicodeError, ContractError, zipfile.BadZipFile):
                raise APIError(400, "invalid_request") from None
            target = self.capability()
            # The current operator capability record establishes native C17 only.
            # Future languages require explicit capability evidence, not browser flags.
            if not target or package.manifest.language != "c17":
                raise APIError(409, "unsupported_target")
            canonical = package.package_bundle
            occupied = db.execute("SELECT COALESCE(SUM(length(data)), 0) FROM packages").fetchone()[
                0
            ]
            if occupied + len(canonical) > PACKAGE_CAPACITY:
                db.commit()
                raise APIError(429, "rate_limited", retryable=True)
            receipt = {
                "schema_version": 1,
                "package_reference": upload_id,
                "package_sha256": hashlib.sha256(canonical).hexdigest(),
                "target": target,
                "language": "c17",
                "sources": package_preview(package),
            }
            # Retain identity/target metadata, not source previews, after payload expiry.
            encoded = json.dumps({key: value for key, value in receipt.items() if key != "sources"})
            if row:
                # An identical re-upload restores an expired payload/reference.
                prior = json.loads(row[1])
                if prior["package_sha256"] != receipt["package_sha256"]:
                    raise APIError(409, "idempotency_conflict")
                receipt = {**prior, "sources": receipt["sources"]}
                db.execute(
                    "UPDATE packages SET data=?, created=? WHERE id=?",
                    (canonical, time.time(), upload_id),
                )
            else:
                db.execute(
                    "INSERT INTO packages VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        upload_id,
                        upload_sha,
                        receipt["package_sha256"],
                        encoded,
                        canonical,
                        time.time(),
                    ),
                )
            db.commit()
        return receipt

    def stop_task(self, task_id):
        identifier(task_id)
        with self.client(10) as client:
            try:
                result = client.stop(task_id)
            except grpc.RpcError as error:
                if error.code() == grpc.StatusCode.UNIMPLEMENTED:
                    raise APIError(503, "incompatible_backend") from None
                raise
        return {"task_id": task_id, "status": result.status}

    def _saved_view(self, task_id):
        with self.database() as db:
            saved = db.execute("SELECT view FROM task_views WHERE id=?", (task_id,)).fetchone()
        return json.loads(saved[0]) if saved else None

    def _task_lock(self, task_id):
        with self._task_locks_guard:
            return self._task_locks.setdefault(task_id, threading.Lock())

    def get_task(self, task_id):
        """Read a task's view. Finished tasks are built once and then served from the ledger;
        concurrent reads of one task wait for a single build instead of repeating it."""
        identifier(task_id)
        saved = self._saved_view(task_id)
        if saved is not None:
            return saved
        with self._task_lock(task_id):
            saved = self._saved_view(task_id)
            if saved is not None:
                return saved
            view = self._read_task(task_id)
            if view["state"] in {"completed", "failed", "rejected"}:
                with self.database() as db:
                    db.execute(
                        "INSERT OR IGNORE INTO task_views VALUES (?, ?)",
                        (task_id, json.dumps(view, sort_keys=True)),
                    )
                    db.commit()
            return view

    def _read_task(self, task_id):
        with self.database() as db:
            row = db.execute("SELECT body FROM requests WHERE id=?", (task_id,)).fetchone()
        with self.client(10) as client:
            result = client.status(task_id)
        try:
            summary = json.loads(result.report_json) if result.report_json else {}
            if not isinstance(summary, dict):
                raise ValueError()
        except ValueError:
            raise APIError(502, "incompatible_backend") from None
        acceptance_policy = None
        if result.acceptance_policy_json:
            try:
                acceptance_policy = json.loads(result.acceptance_policy_json)
                if (
                    not isinstance(acceptance_policy, dict)
                    or acceptance_policy.get("preset") not in {"default", "custom", *PRESETS}
                    or set(acceptance_policy)
                    != {
                        "preset",
                        "maximum_relative_mad",
                        "minimum_relative_improvement",
                        "maximum_memory_regression",
                        "maximum_runtime_regression",
                        "minimum_sample_seconds",
                        "benchmark_alpha",
                        "selection_alpha",
                        "minimum_weighted_gain",
                    }
                    or any(
                        type(value) not in (int, float)
                        or not 0 <= value <= (10 if key == "minimum_sample_seconds" else 1)
                        for key, value in acceptance_policy.items()
                        if key != "preset"
                    )
                ):
                    raise ValueError()
            except (ValueError, TypeError):
                raise APIError(502, "incompatible_backend") from None
        state = {
            "accepted": "queued",
            "running": "running",
            "completed": "completed",
            "failed": "failed",
        }.get(result.status)
        if state is None:
            raise APIError(502, "incompatible_backend")
        reason = summary.get("reason")
        # Only bounded machine labels can cross the browser boundary.
        reason = (
            reason
            if isinstance(reason, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,99}", reason)
            else None
        )
        if state == "failed" and reason == "baseline_rejected":
            state = "rejected"
        normalized = None
        source = False
        sources = {"original": None, "selected": None, "generated": []}
        execution_mode = "unavailable"
        measurements = []
        activity = {
            "backend": "unavailable",
            "backend_identity": None,
            "agent_activity": [],
            "recovery_events": [],
        }
        terminal = state in {"completed", "failed", "rejected"}
        if not terminal:
            with tempfile.TemporaryDirectory(prefix="optimizer-activity-") as temp:
                with self.client(10) as client:
                    directory = client.download_activity(task_id, Path(temp) / "activity")
                activity = Evidence(directory, task_id).activity()
        if terminal:
            # Verify the complete registered snapshot before advertising downloads or results.
            with self.snapshot(task_id) as (directory, snapshot, report):
                evidence = Evidence(directory, task_id)
                source = (directory / "selected-source.zip").is_file()
                proposals = evidence.candidates(report) if state == "completed" else []
                sources = evidence.sources(
                    snapshot.get("selected_source", {}).get("bundle"),
                    report.get("candidates", []) if state == "completed" else [],
                )
                activity = evidence.activity()
            if result.status == "failed":
                reason = label(report.get("reason", "task_failed"))
                state = "rejected" if reason == "baseline_rejected" else "failed"
            measurements = [m for c in proposals for m in c["measurements"]]
            modes = {m["execution_mode"] for m in measurements}
            if len(modes) == 1:
                execution_mode = modes.pop()
            if state == "completed":
                outcomes = {
                    "selected": "candidate_selected",
                    "retained_baseline": "baseline_retained",
                }
                if (
                    report.get("schema_version") != 1
                    or report.get("task_id") != task_id
                    or report.get("status") not in outcomes
                    or not source
                    or report.get("selected_representation") == "llvm-ir-v1"
                    or report.get("selected_source")
                    != {
                        "key": result.selected_source.bundle.key,
                        **reference(result.selected_source.bundle),
                    }
                ):
                    raise APIError(502, "incompatible_backend")
                reason = label(report["reason"])
                selected = next(
                    (
                        c
                        for c in proposals
                        if c["proposal_id"] == report.get("selected_proposal_id")
                    ),
                    None,
                )
                selected_metrics = selected["measurements"] if selected else []
                if report["status"] == "selected":
                    descriptor = next(
                        (
                            c
                            for c in report["candidates"]
                            if c["proposal_id"] == report.get("selected_proposal_id")
                        ),
                        {},
                    )
                    if (
                        not selected
                        or selected["state"] not in {"eligible", "selected"}
                        or descriptor.get("source_sha256") != result.selected_source.bundle.sha256
                    ):
                        raise APIError(502, "incompatible_backend")
                primary = selected_metrics[0] if len(selected_metrics) == 1 else {}
                normalized = {
                    "outcome": outcomes[report["status"]],
                    "reason": reason,
                    "selected_source": reference(result.selected_source.bundle),
                    "report": reference(result.report) if result.HasField("report") else None,
                    "candidates": proposals,
                    "checks": [],
                    "runtime": primary.get("runtime"),
                    "peak_memory": primary.get("peak_memory"),
                    "performance_qualified": primary.get("performance_qualified"),
                    "context": primary.get("context", EMPTY_CONTEXT),
                }
                if "candidate_loop" in report:
                    loop = report["candidate_loop"]
                    if (
                        not isinstance(loop, dict)
                        or type(loop.get("max_tries")) is not int
                        or type(loop.get("tries_used")) is not int
                        or not 1 <= loop["max_tries"] <= 6
                        or not 0 <= loop["tries_used"] <= loop["max_tries"]
                        or loop.get("stop_reason")
                        not in {
                            "improvement_found",
                            "max_tries_reached",
                            "time_budget_exhausted",
                            "call_budget_exhausted",
                            "baseline_invalidated",
                            "no_actionable_progress",
                            "heldout_evaluation_failed",
                        }
                    ):
                        raise APIError(502, "incompatible_backend")
                    normalized["candidate_loop"] = {
                        key: loop[key] for key in ("max_tries", "tries_used", "stop_reason")
                    }
        metadata = json.loads(row[0]) if row else {}
        targets = {m["target"] for m in measurements if m["target"]}
        if len(targets) > 1:
            raise APIError(502, "incompatible_backend")
        target = metadata.get("target")
        if len(targets) == 1:
            measured_target = targets.pop()
            if target and target != measured_target:
                raise APIError(502, "incompatible_backend")
            target = measured_target
        return {
            "schema_version": 1,
            "task_id": task_id,
            **({"acceptance_policy": acceptance_policy} if acceptance_policy else {}),
            "example_id": metadata.get("example_id"),
            "target": target,
            "state": state,
            "stage": result.stage
            if result.stage
            in {
                "queued",
                "baseline",
                "analyzing",
                "checking_workloads",
                "optimizing",
                "collecting_candidates",
                "completed",
                "failed",
            }
            else None,
            "reason": (reason or "task_failed") if state in {"failed", "rejected"} else reason,
            **activity,
            "execution_mode": execution_mode,
            "result": normalized,
            "sources": sources,
            "checks": [
                {
                    "name": "baseline verification",
                    "outcome": "failed",
                    "reason": label(report["failure"]) if report.get("failure") else None,
                }
            ]
            if state == "rejected"
            else [],
            "downloads": {"source": source, "bundle": terminal},
        }

    @contextmanager
    def snapshot(self, task_id):
        identifier(task_id)
        with self.database():
            pass
        with self.client(10) as client:
            if client.status(task_id).status not in {"completed", "failed"}:
                raise APIError(409, "download_unavailable")
        with tempfile.TemporaryDirectory(prefix="optimizer-web-") as temp:
            root = Path(temp)
            with self.client(119) as client:
                directory = client.download(task_id, root / "verified", maximum_bytes=BUDGET)
            snapshot = json.loads((directory / "result.json").read_text())
            report = json.loads((directory / "report.json").read_text())
            if snapshot.get("task_id") != task_id or not isinstance(report, dict):
                raise APIError(502, "incompatible_backend")
            if report.get("task_id", task_id) != task_id or report.get("schema_version", 1) != 1:
                raise APIError(502, "incompatible_backend")
            if snapshot.get("status") == "completed":
                selected = snapshot.get("selected_source", {}).get("bundle", {})
                selected = {**selected, "size_bytes": int(selected.get("size_bytes", -1))}
                if (
                    report.get("schema_version") != 1
                    or report.get("task_id") != task_id
                    or report.get("status") not in {"selected", "retained_baseline"}
                    or report.get("selected_source") != selected
                    or report.get("selected_representation") == "llvm-ir-v1"
                ):
                    raise APIError(502, "incompatible_backend")
            yield directory, snapshot, report

    @contextmanager
    def download(self, task_id, kind):
        if kind not in {"bundle", "source"}:
            raise APIError(400, "invalid_request")
        with self.snapshot(task_id) as (directory, snapshot, report):
            # Validate referenced summaries before publishing either attachment kind.
            if snapshot["status"] == "completed":
                Evidence(directory, task_id).candidates(report)
            if kind == "source":
                output = directory / "selected-source.zip"
                if not output.is_file():
                    raise APIError(409, "download_unavailable")
            else:
                output = directory.parent / "bundle.zip"
                with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
                    for path in sorted(directory.rglob("*")):
                        if path.is_file():
                            if output.stat().st_size + path.stat().st_size + 1024 > BUDGET:
                                raise APIError(413, "invalid_request")
                            archive.write(path, path.relative_to(directory).as_posix())
                if output.stat().st_size > BUDGET:
                    raise APIError(413, "invalid_request")
            yield output


def reference(ref):
    return {"sha256": ref.sha256, "size_bytes": ref.size_bytes}


def package_preview(package):
    if sum(map(len, package.sources.values())) > 128 * 1024:
        return []
    return [
        {"name": name, "text": data.decode("utf-8")}
        for name, data in sorted(package.sources.items())
    ]
