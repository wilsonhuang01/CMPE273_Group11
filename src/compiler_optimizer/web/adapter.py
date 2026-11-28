"""RPC-only optimizer access and durable, environment-bound submission identities."""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import grpc
from google.protobuf.json_format import ParseDict

from compiler_optimizer.client import OptimizerClient, client_channel, message_json, prepare_upload
from compiler_optimizer.shared.manifest import ContractError
from compiler_optimizer.shared.transfer import validate_task_id
from compiler_optimizer.shared.v1 import contracts_pb2 as pb
from compiler_optimizer.workers.package import read_package

ROOT = Path(__file__).resolve().parents[3]
BUDGET = 512 * 1024**2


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
        )


class Adapter:
    def __init__(self, settings, client_factory=None):
        self.settings = settings
        self.client_factory = client_factory
        # Secret values are never written to the ledger or included in environment identity.
        self.environment = json.dumps(
            [settings.endpoint, settings.tls, settings.ca, settings.token_env], sort_keys=True
        )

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
                and target in {"linux-aarch64", "linux-x86_64"}
            )
            return target if valid else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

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
        package = read_package(self.settings.example)
        return {
            "schema_version": 1,
            "examples": [
                {
                    "id": "sum-array",
                    "label": "Integer array sum (C17)",
                    "language": "c17",
                    "description": (
                        "Read a count from 0 to 100,000 followed by that many integers "
                        "from -1,000,000 to 1,000,000; print their sum."
                    ),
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
            ],
        }

    def submit(self, body):
        identifier(body["request_id"])
        if body["example_id"] != "sum-array":
            raise APIError(404, "example_not_found")
        encoded = json.dumps(body, sort_keys=True)
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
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
                package = read_package(self.settings.example)
                data = package.package_bundle
                if hashlib.sha256(data).hexdigest() != body["example_sha256"]:
                    raise APIError(409, "idempotency_conflict")
                with tempfile.TemporaryDirectory() as temp:
                    header = prepare_upload(package, Path(temp) / "request.json", body["target"])
                header.meta.task_id = body["request_id"]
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

    def get_task(self, task_id):
        identifier(task_id)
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
        terminal = state in {"completed", "failed", "rejected"}
        if terminal:
            # Verify the complete registered snapshot before advertising downloads or results.
            with self.download(task_id, "bundle") as path:
                with zipfile.ZipFile(path) as archive:
                    report = json.loads(archive.read("report.json"))
                    source = "selected-source.zip" in archive.namelist()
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
                    or not reason
                ):
                    raise APIError(502, "incompatible_backend")
                normalized = {
                    "outcome": outcomes[report["status"]],
                    "reason": reason,
                    "selected_source": reference(result.selected_source.bundle),
                    "report": reference(result.report) if result.HasField("report") else None,
                    "candidates": candidates(report),
                    "checks": [],
                    "runtime": None,
                    "peak_memory": None,
                    "performance_qualified": None,
                    "context": dict.fromkeys(("worker", "hardware", "compiler", "image_digest")),
                }
        metadata = json.loads(row[0]) if row else {}
        return {
            "schema_version": 1,
            "task_id": task_id,
            "example_id": metadata.get("example_id"),
            "target": metadata.get("target"),
            "state": state,
            "stage": result.stage
            if result.stage
            in {"queued", "baseline", "optimizing", "collecting_candidates", "completed", "failed"}
            else None,
            "reason": (reason or "task_failed") if state in {"failed", "rejected"} else reason,
            "backend": "unavailable",
            "backend_identity": None,
            "execution_mode": "unavailable",
            "result": normalized,
            "downloads": {"source": source, "bundle": terminal},
        }

    @contextmanager
    def download(self, task_id, kind):
        identifier(task_id)
        if kind not in {"bundle", "source"}:
            raise APIError(400, "invalid_request")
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
            if kind == "source":
                output = directory / "selected-source.zip"
                if not output.is_file():
                    raise APIError(409, "download_unavailable")
            else:
                output = root / "bundle.zip"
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


def candidates(report):
    rows = report.get("candidates", [])
    if not isinstance(rows, list) or len(rows) > 100:
        raise APIError(502, "incompatible_backend")
    result = []
    for row in rows:
        try:
            validate_task_id(row["proposal_id"])
            labels = [row["state"], *row["reasons"]]
            if not all(
                isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,99}", v) for v in labels
            ):
                raise ValueError()
            result.append(
                {
                    "proposal_id": row["proposal_id"],
                    "state": row["state"],
                    "reasons": row["reasons"],
                    "checks": [],
                }
            )
        except (ValueError, KeyError, TypeError):
            raise APIError(502, "incompatible_backend") from None
    return result
