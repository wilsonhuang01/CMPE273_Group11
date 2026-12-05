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
from test_strictness import custom_criteria
from test_transfer import TOKEN, running_service

from compiler_optimizer.shared.manifest import ContractError
from compiler_optimizer.shared.v1 import contracts_pb2 as pb
from compiler_optimizer.web.adapter import Adapter, APIError, Settings
from compiler_optimizer.web.admin import AdminReader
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
    assert rpc.submit.call_args.args[0].website_task
    assert reply.headers["cache-control"] == "no-store"


def test_admin_access_and_task_filter(setup, monkeypatch):
    adapter, rpc = setup
    task_id = str(uuid4())
    rpc.recent_tasks.return_value = [pb.TaskRunSummary(task_id=task_id, status="running")]

    def agent_calls(self, role, selected):
        assert selected == task_id
        if role == "critic":
            return None
        if role == "performance":
            return pb.ModelCalls(calls=[pb.ModelCallSummary(task_id=task_id, input_tokens=0)])
        return pb.ModelCalls()

    monkeypatch.setattr(AdminReader, "agent_calls", agent_calls)
    monkeypatch.delenv("WEB_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("WEB_HOST", "0.0.0.0")
    http = TestClient(create_app(adapter))
    assert http.get("/admin").status_code == 404
    assert http.get("/api/v1/admin").status_code == 404
    assert http.get("/static/admin.html").status_code != 200
    monkeypatch.setenv("WEB_HOST", "127.0.0.1")
    assert http.get("/admin").status_code == 404
    local = TestClient(create_app(adapter), base_url="http://localhost", client=("127.0.0.1", 1234))
    assert local.get("/admin").status_code == 200
    assert local.get("/admin", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 404
    assert local.get("/admin", headers={"Host": "example.test"}).status_code == 404
    monkeypatch.setenv("WEB_ADMIN_PASSWORD", "test-secret")
    assert http.get("/admin").status_code == 401
    assert http.get("/api/v1/admin", auth=("admin", "wrong")).status_code == 401
    auth = ("admin", "test-secret")
    assert http.get("/admin", auth=auth).status_code == 200
    assert http.get("/api/v1/admin?task_id=invalid", auth=auth).status_code == 400
    reply = http.get("/api/v1/admin", params={"task_id": task_id}, auth=auth)
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"
    assert reply.json()["tasks"][0]["task_id"] == task_id
    assert reply.json()["calls"][0]["input_tokens"] == 0
    assert reply.json()["calls"][0]["output_tokens"] is None
    assert reply.json()["unavailable_agents"] == ["critic"]


def test_only_admin_can_change_the_bedrock_model(setup, monkeypatch):
    adapter, rpc = setup
    monkeypatch.setenv("WEB_ADMIN_PASSWORD", "test-secret")
    http = TestClient(create_app(adapter))
    model = "us.anthropic.claude-sonnet-4-6"
    url = "/api/v1/admin/bedrock-model"
    auth = ("admin", "test-secret")
    rpc.bedrock_model.return_value = pb.BedrockModelSetting(selectable=True)
    rpc.set_bedrock_model.return_value = pb.BedrockModelSetting(model_id=model, selectable=True)
    assert set(http.get(url, auth=auth).json()["models"]) == {
        "qwen.qwen3-coder-next",
        model,
        "us.amazon.ergo-1.0",
        "openai.gpt-oss-120b-1:0",
        "deepseek.v3.2",
        "mistral.devstral-2-123b",
        "minimax.minimax-m2.5",
        "moonshotai.kimi-k2.5",
    }
    assert http.put(url, json={"model_id": model}).status_code == 401
    assert http.put(url, json={"model_id": "unknown"}, auth=auth).status_code == 400
    for previous in (
        "us.anthropic.claude-sonnet-5-5",
        "us.anthropic.claude-haiku-5-5",
        "us.openai.gpt-6.2-sol",
    ):
        assert http.put(url, json={"model_id": previous}, auth=auth).status_code == 400
    assert (
        http.put(
            url, json={"model_id": model}, headers={"Origin": "http://other.test"}, auth=auth
        ).status_code
        == 400
    )
    rpc.set_bedrock_model.assert_not_called()
    assert http.put(url, json={"model_id": model}, auth=auth).json() == {"model_id": model}
    rpc.set_bedrock_model.assert_called_once_with(model)


def test_http_strictness_is_bound_to_saved_request_and_rpc_header(setup):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    body = {**submission(adapter), "strictness_policy": "relaxed"}
    validate("submission", body)
    assert http.post("/api/v1/tasks", json=body).status_code == 202
    assert rpc.submit.call_args.args[0].strictness_policy == "relaxed"
    assert (
        http.post("/api/v1/tasks", json={**body, "strictness_policy": "strict"}).status_code == 409
    )
    assert (
        http.post("/api/v1/tasks", json={**body, "strictness_policy": "unchecked"}).status_code
        == 400
    )


@pytest.mark.parametrize("preset", ["strict", "balanced", "relaxed", "custom"])
def test_http_strictness_is_frozen_and_reported_through_real_rpc(setup, monkeypatch, preset):
    adapter, _ = setup
    with running_service(adapter.settings.ledger.parent / "policy-rpc") as (repo, _, _, _, _, port):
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
        body = {**submission(adapter), "target": "linux-x86_64", "strictness_policy": preset}
        if preset == "custom":
            body["strictness_criteria"] = custom_criteria()
        validate("submission", body)
        response = http.post("/api/v1/tasks", json=body)
        assert response.status_code == 202, response.text
        task = http.get(response.json()["status_url"])
        assert task.status_code == 200, task.text
        validate("task", task.json())
        assert task.json()["acceptance_policy"]["preset"] == preset
        frozen = repo.get_execution(body["request_id"])["configuration"]
        assert (
            task.json()["acceptance_policy"]["maximum_relative_mad"]
            == frozen["benchmark_plan"]["maximum_relative_mad"]
        )


@pytest.mark.parametrize(
    "change",
    [
        {"strictness_policy": "custom"},
        {"strictness_policy": "balanced", "strictness_criteria": custom_criteria()},
        {
            "strictness_policy": "custom",
            "strictness_criteria": {**custom_criteria(), "variability_percent": "<script>"},
        },
        {
            "strictness_policy": "custom",
            "strictness_criteria": {**custom_criteria(), "significance_percent": 100},
        },
        {
            "strictness_policy": "custom",
            "strictness_criteria": {**custom_criteria(), "variability_percent": True},
        },
        {"strictness_policy": "custom", "strictness_criteria": {**custom_criteria(), "unknown": 1}},
    ],
)
def test_invalid_custom_policy_fails_before_rpc(setup, change):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    response = http.post("/api/v1/tasks", json={**submission(adapter), **change})
    assert response.status_code == 400
    rpc.submit.assert_not_called()


def test_duplicate_custom_fields_are_rejected_before_rpc(setup):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    body = {
        **submission(adapter),
        "strictness_policy": "custom",
        "strictness_criteria": custom_criteria(),
    }
    encoded = json.dumps(body).replace(
        '"variability_percent": 20', '"variability_percent": 20, "variability_percent": 80'
    )
    response = http.post(
        "/api/v1/tasks", content=encoded, headers={"content-type": "application/json"}
    )
    assert response.status_code == 400
    rpc.submit.assert_not_called()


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


def test_homepage_example_download_can_be_uploaded(setup):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    url = "/example-package.zip"
    assert f'href="{url}"' in http.get("/").text
    archive = http.get(url)
    assert archive.status_code == 200
    assert archive.headers["content-type"] == "application/zip"
    assert archive.headers["content-disposition"] == (
        'attachment; filename="sum-array-unused-variables.zip"'
    )
    package = read_package(ROOT / "examples/sum-array-unused-variables")
    assert archive.content == package.package_bundle
    receipt = http.post(
        "/api/v1/packages",
        content=archive.content,
        headers={
            "content-type": "application/zip",
            "x-upload-id": str(uuid4()),
            "x-package-sha256": hashlib.sha256(archive.content).hexdigest(),
        },
    )
    assert receipt.status_code == 201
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


@pytest.mark.parametrize(
    "example_id",
    [
        "sum-array",
        "dot-product",
        "array-stats",
        "matrix-multiply",
        "prefix-sum",
        "histogram",
        "insertion-sort",
        "linear-search",
        "convolution",
        "sum-array-slow",
        "prefix-sum-slow",
        "distinct-count-slow",
        "inversion-count-slow",
        "sum-array-unused-variables",
        "count-negatives-reparsed",
    ],
)
def test_catalog_examples_submit_the_selected_package(setup, example_id):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    catalog = http.get("/api/v1/examples").json()
    validate("examples", catalog)
    assert {item["id"] for item in catalog["examples"]} == {
        "sum-array",
        "dot-product",
        "array-stats",
        "matrix-multiply",
        "prefix-sum",
        "histogram",
        "insertion-sort",
        "linear-search",
        "convolution",
        "sum-array-slow",
        "prefix-sum-slow",
        "distinct-count-slow",
        "inversion-count-slow",
        "sum-array-unused-variables",
        "count-negatives-reparsed",
    }
    example = next(item for item in catalog["examples"] if item["id"] == example_id)
    package = read_package(ROOT / "examples" / example_id)
    assert example["sources"] == [{"name": "main.c", "text": package.sources["main.c"].decode()}]
    body = {
        "schema_version": 1,
        "request_id": str(uuid4()),
        "example_id": example_id,
        "example_sha256": example["example_sha256"],
        "target": example["target"],
    }
    validate("submission", body)
    assert http.post("/api/v1/tasks", json=body).status_code == 202
    assert rpc.submit.call_args.args[1] == package.package_bundle
    assert http.post("/api/v1/tasks", json=body).status_code == 202
    assert rpc.submit.call_args.args[1] == package.package_bundle


def test_every_response_carries_browser_security_headers(setup):
    adapter, _ = setup
    http = TestClient(create_app(adapter))
    for response in (http.get("/"), http.get("/static/app.mjs"), http.get("/no-such-page")):
        headers = response.headers
        policy = headers["content-security-policy"]
        assert "default-src 'none'" in policy and "script-src 'self'" in policy
        assert "frame-ancestors 'none'" in policy and "unsafe-inline" not in policy
        assert headers["x-frame-options"] == "DENY"
        assert headers["strict-transport-security"].startswith("max-age=")
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "no-referrer"
    # The page itself must not need anything the policy forbids.
    page = (ROOT / "src/compiler_optimizer/web/static/index.html").read_text()
    assert "<script>" not in page and "style=" not in page and " on" + "click=" not in page


def test_unknown_paths_are_not_found(setup):
    adapter, _ = setup
    http = TestClient(create_app(adapter))
    response = http.get("/no-such-page")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert http.get("/static/missing.mjs").status_code == 404
    assert http.get("/tasks/invalid").status_code == 400


def test_the_server_does_not_announce_itself():
    source = (ROOT / "src/compiler_optimizer/web/__main__.py").read_text()
    assert "server_header=False" in source
