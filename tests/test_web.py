"""Browser boundary, durable retry identities and real RPC transfer integration."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import grpc
import pytest
from jsonschema import Draft202012Validator
from test_dispatch import dispatcher
from test_transfer import TOKEN, running_service

from compiler_optimizer.shared.manifest import ContractError
from compiler_optimizer.shared.v1 import contracts_pb2 as pb
from compiler_optimizer.web.adapter import Adapter, APIError, Settings
from compiler_optimizer.workers.package import read_package

TestClient = pytest.importorskip("fastapi.testclient").TestClient
create_app = pytest.importorskip("compiler_optimizer.web.app").create_app

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "contracts/web/v1/schema.json").read_text())


def validate(name, value):
    Draft202012Validator({**SCHEMA, "oneOf": [{"$ref": f"#/$defs/{name}"}]}).validate(value)


@pytest.fixture
def setup(tmp_path):
    capability = tmp_path / "capability.json"
    record = json.loads((ROOT / "docs/evidence/website-demo-w03.json").read_text())
    capability.write_text(json.dumps(record))
    settings = Settings(ledger=tmp_path / "ledger.sqlite3", capability=capability)
    rpc = Mock()
    rpc.status.return_value = pb.OptimizationResult(status="accepted", stage="queued")

    def download_activity(task_id, destination):
        destination.mkdir()
        (destination / "artifacts.json").write_text(
            json.dumps({"task_id": task_id, "artifacts": []})
        )
        return destination

    rpc.download_activity.side_effect = download_activity
    adapter = Adapter(settings, lambda timeout: rpc)
    return adapter, rpc


def submission(adapter):
    return {
        "schema_version": 1,
        "request_id": str(uuid4()),
        "example_id": "sum-array",
        "example_sha256": hashlib.sha256(
            read_package(adapter.settings.example).package_bundle
        ).hexdigest(),
        "target": "linux-aarch64",
    }


def test_http_submission_and_read_contracts(setup):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    assert http.get("/").status_code == 200
    catalog = http.get("/api/v1/examples")
    validate("examples", catalog.json())
    assert catalog.json()["examples"][0]["ready"]
    assert http.get("/readyz").status_code == 200
    body = submission(adapter)
    reply = http.post("/api/v1/tasks", json=body)
    assert reply.status_code == 202
    validate("receipt", reply.json())
    assert reply.headers["location"] == reply.json()["status_url"]
    task = http.get(reply.headers["location"])
    validate("task", task.json())
    assert task.json()["state"] == "queued"
    assert rpc.submit.call_count == 1
    assert reply.headers["cache-control"] == "no-store"


def test_browser_assets_and_permalink_do_not_submit(setup):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    root = http.get("/")
    task_id = str(uuid4())
    assert http.get(f"/tasks/{task_id}").content == root.content
    assert http.get("/tasks/invalid").status_code == 400
    for asset, media in [
        ("app.mjs", "javascript"),
        ("submission.mjs", "javascript"),
        ("polling.mjs", "javascript"),
        ("results.mjs", "javascript"),
        ("packages.mjs", "javascript"),
        ("style.css", "text/css"),
    ]:
        response = http.get(f"/static/{asset}")
        assert response.status_code == 200
        assert media in response.headers["content-type"]
        assert response.headers["cache-control"] == "no-store"
    rpc.submit.assert_not_called()


def test_restart_concurrent_retry_and_release_snapshot(setup):
    adapter, rpc = setup
    body = submission(adapter)
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(adapter.submit, [body] * 5))
    headers = [call.args[0].SerializeToString() for call in rpc.submit.call_args_list]
    assert len(set(headers)) == 1
    # A release can remove the old example; unresolved retries still use their snapshot.
    restarted = Adapter(
        replace(adapter.settings, example=Path("/does-not-exist")), lambda timeout: rpc
    )
    restarted.submit(body)
    assert rpc.submit.call_args.args[0].SerializeToString() == headers[0]
    with pytest.raises(APIError) as error:
        restarted.submit({**body, "example_sha256": "a" * 64})
    assert error.value.code == "idempotency_conflict"
    switched = Adapter(replace(adapter.settings, endpoint="localhost:12345"), lambda _: rpc)
    with pytest.raises(APIError) as error:
        switched.get_task(body["request_id"])
    assert error.value.status == 503


@pytest.mark.parametrize(
    "change,status",
    [
        ({"request_id": "invalid"}, 400),
        ({"schema_version": True}, 400),
        ({"extra": "forbidden"}, 400),
        ({"example_id": "../secret"}, 404),
        ({"target": "linux-x86_64"}, 409),
        ({"example_sha256": "0" * 64}, 409),
    ],
)
def test_bad_submission(setup, change, status):
    adapter, rpc = setup
    reply = TestClient(create_app(adapter)).post(
        "/api/v1/tasks", json={**submission(adapter), **change}
    )
    assert reply.status_code == status
    validate("error", reply.json())
    rpc.submit.assert_not_called()


def test_http_origin_size_query_and_readiness(setup):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    assert (
        http.post(
            "/api/v1/tasks",
            json=submission(adapter),
            headers={"Origin": "https://elsewhere.example"},
        ).status_code
        == 400
    )
    assert (
        http.post(
            "/api/v1/tasks", content=b"x" * 4097, headers={"Content-Type": "application/json"}
        ).status_code
        == 413
    )
    assert http.get("/api/v1/tasks/invalid").status_code == 400
    task_id = str(uuid4())
    assert http.get(f"/api/v1/tasks/{task_id}/download?path=/etc/passwd").status_code == 400
    assert http.get(f"/api/v1/tasks/{task_id}/download").status_code == 409
    adapter.settings.capability.unlink()
    assert not http.get("/api/v1/examples").json()["examples"][0]["ready"]
    assert http.get("/readyz").status_code == 503
    rpc.submit.assert_not_called()


@pytest.mark.parametrize(
    "code,status",
    [
        (grpc.StatusCode.NOT_FOUND, 404),
        (grpc.StatusCode.UNAVAILABLE, 503),
        (grpc.StatusCode.UNAUTHENTICATED, 503),
        (grpc.StatusCode.PERMISSION_DENIED, 503),
        (grpc.StatusCode.DEADLINE_EXCEEDED, 504),
        (grpc.StatusCode.FAILED_PRECONDITION, 502),
        (grpc.StatusCode.RESOURCE_EXHAUSTED, 503),
    ],
)
def test_rpc_errors_are_sanitized(setup, code, status):
    adapter, rpc = setup
    error = grpc.RpcError("secret/backend/path")
    error.code = lambda: code
    rpc.status.side_effect = error
    reply = TestClient(create_app(adapter)).get(f"/api/v1/tasks/{uuid4()}")
    assert reply.status_code == status
    validate("error", reply.json())
    assert "secret" not in reply.text


def test_integrity_error_is_not_a_download(setup):
    adapter, rpc = setup
    rpc.status.return_value = pb.OptimizationResult(status="completed")
    rpc.download.side_effect = ContractError("download hash mismatch /private/secret")
    reply = TestClient(create_app(adapter)).get(f"/api/v1/tasks/{uuid4()}/download")
    assert reply.status_code == 502
    assert reply.json()["error"]["code"] == "integrity_error"
    assert "secret" not in reply.text


def test_api_through_real_rpc(setup, monkeypatch):
    adapter, _ = setup
    with running_service(adapter.settings.ledger.parent / "rpc") as (repo, runner, _, _, _, port):
        monkeypatch.setenv("WEB_TEST_TOKEN", TOKEN)
        settings = replace(
            adapter.settings, endpoint=f"127.0.0.1:{port}", token_env="WEB_TEST_TOKEN"
        )
        record = json.loads(settings.capability.read_text())
        record["configuration"]["coordinator_endpoint"] = settings.endpoint
        record["native_capability"]["target"] = "linux-x86_64"
        settings.capability.write_text(json.dumps(record))
        adapter = Adapter(settings)
        http = TestClient(create_app(adapter))
        assert http.get("/readyz").status_code == 200
        body = submission(adapter)
        body["target"] = "linux-x86_64"
        receipt = http.post("/api/v1/tasks", json=body)
        assert receipt.status_code == 202, receipt.text
        task_url = receipt.json()["status_url"]
        assert http.get(task_url).json()["state"] == "queued"
        dispatcher(repo, runner).run_once()
        completed = http.get(task_url)
        assert completed.status_code == 200, completed.text
        validate("task", completed.json())
        assert completed.json()["result"]["outcome"] == "candidate_selected"
        for kind in ("source", "bundle"):
            reply = http.get(task_url + "/download?kind=" + kind)
            assert reply.status_code == 200, reply.text
            assert reply.content.startswith(b"PK")
        assert http.post("/api/v1/tasks", json=body).json() == receipt.json()
        assert len(repo.list_tasks()) == 1


def test_force_stop_endpoint_is_same_origin_and_idempotent(setup):
    adapter, rpc = setup
    task = str(uuid4())
    rpc.stop.return_value = pb.OptimizationResult(task_id=task, status="failed")
    http = TestClient(create_app(adapter))
    url = f"/api/v1/tasks/{task}/stop"
    for _ in range(2):
        response = http.post(url)
        assert response.status_code == 200
        assert response.json() == {"task_id": task, "status": "failed"}
    assert rpc.stop.call_count == 2
    rpc.submit.assert_not_called()
    assert http.post(url, headers={"Origin": "https://other.example"}).status_code == 400
    assert http.post(url, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 400
    assert http.post(url + "?force=true").status_code == 400
    assert http.post(url, json={}).status_code == 400
    assert http.post("/api/v1/tasks/invalid/stop").status_code == 400
    assert rpc.stop.call_count == 2


def test_force_stop_through_real_rpc_and_terminal_snapshot(setup, monkeypatch):
    adapter, _ = setup
    with running_service(adapter.settings.ledger.parent / "stop-rpc") as (repo, _, _, _, _, port):
        monkeypatch.setenv("WEB_TEST_TOKEN", TOKEN)
        settings = replace(
            adapter.settings, endpoint=f"127.0.0.1:{port}", token_env="WEB_TEST_TOKEN"
        )
        record = json.loads(settings.capability.read_text())
        record["configuration"]["coordinator_endpoint"] = settings.endpoint
        record["native_capability"]["target"] = "linux-x86_64"
        settings.capability.write_text(json.dumps(record))
        adapter = Adapter(settings)
        http = TestClient(create_app(adapter))
        body = submission(adapter)
        body["target"] = "linux-x86_64"
        receipt = http.post("/api/v1/tasks", json=body)
        assert receipt.status_code == 202
        task_url = receipt.json()["status_url"]
        assert http.post(task_url + "/stop").status_code == 200
        response = http.get(task_url)
        assert response.status_code == 200, response.text
        validate("task", response.json())
        assert response.json()["state"] == "failed"
        assert response.json()["reason"] == "user_stopped"
        assert repo.pending_executions() == []


def test_cancel_reports_missing_backend_rpc_as_incompatible(setup):
    adapter, rpc = setup

    class MissingRPC(grpc.RpcError):
        def code(self):
            return grpc.StatusCode.UNIMPLEMENTED

    rpc.stop.side_effect = MissingRPC()
    response = TestClient(create_app(adapter)).post(f"/api/v1/tasks/{uuid4()}/stop")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "incompatible_backend"
    assert response.json()["error"]["retryable"] is False
