"""Bounded ZIP intake, durable upload references and uploaded-package RPC workflow."""

import asyncio
import hashlib
import io
import json
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import grpc
import pytest
from test_dispatch import dispatcher
from test_transfer import TOKEN, running_service
from test_web import TestClient, create_app, validate
from test_web import setup as setup

from compiler_optimizer.web.adapter import PACKAGE_TTL, Adapter, APIError
from compiler_optimizer.workers.package import bundle, read_package

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/sum-array"


def upload(http, data, upload_id=None, **headers):
    return http.post(
        "/api/v1/packages",
        content=data,
        headers={
            "Content-Type": "application/zip",
            "X-Upload-ID": upload_id or str(uuid4()),
            "X-Package-SHA256": hashlib.sha256(data).hexdigest(),
            **headers,
        },
    )


def body(receipt):
    return {
        "schema_version": 1,
        "request_id": str(uuid4()),
        "package_reference": receipt["package_reference"],
        "package_sha256": receipt["package_sha256"],
        "target": receipt["target"],
    }


def archive(entries, *, compression=zipfile.ZIP_STORED, mode=stat.S_IFREG | 0o644):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as zipped:
        for name, data in entries:
            info = zipfile.ZipInfo(name)
            info.external_attr = mode << 16
            zipped.writestr(info, data, compress_type=compression)
    return output.getvalue()


def test_upload_canonicalizes_valid_zip_and_never_starts_a_task(setup):
    adapter, rpc = setup
    package = read_package(EXAMPLE)
    data = archive(list(reversed(sorted(package.files.items()))))
    assert data != package.package_bundle
    http = TestClient(create_app(adapter))
    reply = upload(http, data)
    assert reply.status_code == 201, reply.text
    validate("package_receipt", reply.json())
    assert reply.json()["package_sha256"] == hashlib.sha256(package.package_bundle).hexdigest()
    assert reply.json()["sources"][0]["name"] == "main.c"
    assert reply.headers["cache-control"] == "no-store"
    rpc.submit.assert_not_called()


def test_upload_retries_survive_restart_and_concurrent_requests(setup):
    adapter, rpc = setup
    data = read_package(EXAMPLE).package_bundle
    upload_id = str(uuid4())
    digest = hashlib.sha256(data).hexdigest()
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(
            pool.map(lambda _: adapter.upload_package(upload_id, digest, data), range(4))
        )
    assert all(receipt == receipts[0] for receipt in receipts)
    restarted = Adapter(adapter.settings, lambda _: rpc)
    assert restarted.upload_package(upload_id, digest, data) == receipts[0]
    with adapter.database() as db:
        assert db.execute("SELECT COUNT(*) FROM packages").fetchone()[0] == 1
    with pytest.raises(APIError) as error:
        restarted.upload_package(upload_id, hashlib.sha256(b"different").hexdigest(), b"different")
    assert error.value.code == "idempotency_conflict"
    rpc.submit.assert_not_called()


@pytest.mark.parametrize(
    "case",
    [
        "traversal",
        "duplicate",
        "symlink",
        "compressed",
        "directory",
        "missing_manifest",
        "missing_test",
        "encoding",
        "manifest_flags",
        "cpp",
        "cuda",
        "file_count",
        "filename_encoding",
    ],
)
def test_invalid_or_unsupported_packages_do_not_reach_rpc(setup, case):
    adapter, rpc = setup
    files = dict(read_package(EXAMPLE).files)
    entries = list(files.items())
    options = {}
    if case == "file_count":
        entries.extend((f"extra{i}.txt", b"") for i in range(100))
    elif case == "filename_encoding":
        entries.append(("e.c", b"/* extra */"))
    elif case == "traversal":
        entries.append(("../outside.c", b"bad"))
    elif case == "duplicate":
        entries.append(entries[0])
    elif case == "symlink":
        options["mode"] = stat.S_IFLNK | 0o777
    elif case == "compressed":
        options["compression"] = zipfile.ZIP_DEFLATED
    elif case == "directory":
        entries.append(("directory/", b""))
    elif case == "missing_manifest":
        entries = [(n, d) for n, d in entries if n != "submission.json"]
    elif case == "missing_test":
        entries = [(n, d) for n, d in entries if n != "tests/mixed.out"]
    elif case == "encoding":
        entries = [(n, b"\xff" if n == "main.c" else d) for n, d in entries]
    else:
        manifest = json.loads(files["submission.json"])
        if case == "manifest_flags":
            manifest["compiler_flags"] = ["-unsafe"]
        elif case == "cpp":
            manifest["language"] = "cpp17"
        else:
            manifest["language"] = "cuda17"
        entries = [
            (n, json.dumps(manifest).encode() if n == "submission.json" else d) for n, d in entries
        ]
    if case == "duplicate":
        with pytest.warns(UserWarning, match="Duplicate name"):
            data = archive(entries, **options)
    else:
        data = archive(entries, **options)
    if case == "filename_encoding":
        data = data.replace(b"e.c", b"\x82.c")  # CP437 name without the UTF-8 ZIP flag.
    reply = upload(TestClient(create_app(adapter)), data)
    assert reply.status_code in {400, 409}, reply.text
    validate("error", reply.json())
    rpc.submit.assert_not_called()
    with adapter.database() as db:
        assert db.execute("SELECT COUNT(*) FROM packages").fetchone()[0] == 0


def test_upload_http_boundaries_and_capacity(setup, monkeypatch):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    data = read_package(EXAMPLE).package_bundle
    for headers, status in [
        ({"Origin": "https://elsewhere.example"}, 400),
        ({"X-Upload-ID": "invalid"}, 400),
        ({"X-Package-SHA256": "0" * 64}, 400),
        ({"Content-Type": "application/octet-stream"}, 400),
        ({"Content-Length": str(12 * 1024**2 + 1)}, 413),
    ]:
        assert upload(http, data, **headers).status_code == status
    assert upload(http, b"not zip").status_code == 400
    monkeypatch.setattr("compiler_optimizer.web.adapter.PACKAGE_CAPACITY", 1)
    limited = upload(http, data)
    assert limited.status_code == 429 and limited.headers["retry-after"] == "2"
    rpc.submit.assert_not_called()


def test_expiry_rehydration_keeps_package_and_submission_identities(setup):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    data = read_package(EXAMPLE).package_bundle
    upload_id = str(uuid4())
    receipt = upload(http, data, upload_id).json()
    submission = body(receipt)
    with adapter.database() as db:
        metadata = json.loads(
            db.execute("SELECT receipt FROM packages WHERE id=?", (upload_id,)).fetchone()[0]
        )
        assert "sources" not in metadata
        db.execute("UPDATE packages SET created=created-?", (PACKAGE_TTL + 1,))
    missing = http.post("/api/v1/tasks", json=submission)
    assert missing.status_code == 409 and missing.json()["error"]["code"] == "package_unavailable"
    rpc.submit.assert_not_called()
    assert upload(http, data, upload_id).json() == receipt
    lost = grpc.RpcError()
    lost.code = lambda: grpc.StatusCode.UNAVAILABLE
    rpc.submit.side_effect = lost
    assert http.post("/api/v1/tasks", json=submission).status_code == 503
    header = rpc.submit.call_args.args[0].SerializeToString()
    with adapter.database() as db:
        db.execute("UPDATE packages SET created=created-?", (PACKAGE_TTL + 1,))
        db.execute("UPDATE packages SET data=NULL")
    rpc.submit.side_effect = None
    restarted = TestClient(create_app(Adapter(adapter.settings, lambda _: rpc)))
    accepted = restarted.post("/api/v1/tasks", json=submission)
    assert accepted.status_code == 202
    assert rpc.submit.call_args.args[0].SerializeToString() == header
    assert accepted.json()["task_id"] == submission["request_id"]


def test_uploaded_package_uses_real_rpc_status_and_verified_downloads(setup, monkeypatch):
    adapter, _ = setup
    with running_service(adapter.settings.ledger.parent / "rpc") as (repo, runner, _, _, _, port):
        monkeypatch.setenv("WEB_UPLOAD_TEST_TOKEN", TOKEN)
        settings = replace(
            adapter.settings, endpoint=f"127.0.0.1:{port}", token_env="WEB_UPLOAD_TEST_TOKEN"
        )
        record = json.loads(settings.capability.read_text())
        record["configuration"]["coordinator_endpoint"] = settings.endpoint
        record["native_capability"]["target"] = "linux-x86_64"
        settings.capability.write_text(json.dumps(record))
        http = TestClient(create_app(Adapter(settings)))
        files = dict(read_package(EXAMPLE).files)
        files["main.c"] += b"\n/* uploaded package RPC test */\n"
        receipt = upload(http, bundle(files)).json()
        submission = body(receipt)
        accepted = http.post("/api/v1/tasks", json=submission)
        assert accepted.status_code == 202, accepted.text
        url = accepted.json()["status_url"]
        assert http.get(url).json()["state"] == "queued"
        dispatcher(repo, runner).run_once()
        result = http.get(url)
        assert result.status_code == 200, result.text
        validate("task", result.json())
        assert result.json()["example_id"] is None
        assert "uploaded package RPC test" in result.json()["sources"]["original"][0]["text"]
        for kind in ("source", "bundle"):
            reply = http.get(url + "/download?kind=" + kind)
            assert reply.status_code == 200
            assert hashlib.sha256(reply.content).hexdigest() == reply.headers["x-content-sha256"]
        assert http.post("/api/v1/tasks", json=submission).json() == accepted.json()
        assert len(repo.list_tasks()) == 1


def test_upload_body_deadline_is_bounded(setup, monkeypatch):
    adapter, rpc = setup
    app = create_app(adapter)
    endpoint = next(
        route.endpoint for route in app.routes if getattr(route, "path", "") == "/api/v1/packages"
    )
    timeout = asyncio.timeout
    monkeypatch.setattr("compiler_optimizer.web.app.asyncio.timeout", lambda _: timeout(0.001))

    class Request:
        headers = {
            "content-type": "application/zip",
            "x-upload-id": str(uuid4()),
            "x-package-sha256": "a" * 64,
        }
        query_params = {}

        async def stream(self):
            await asyncio.Event().wait()
            yield b""

    with pytest.raises(APIError) as error:
        asyncio.run(endpoint(Request()))
    assert error.value.status == 504
    rpc.submit.assert_not_called()


def test_chunked_and_expanded_content_limits_are_enforced(setup):
    adapter, rpc = setup
    http = TestClient(create_app(adapter))
    too_large = b"x" * (12 * 1024**2 + 1)
    reply = http.post(
        "/api/v1/packages",
        content=iter([too_large]),
        headers={
            "Content-Type": "application/zip",
            "X-Upload-ID": str(uuid4()),
            "X-Package-SHA256": hashlib.sha256(too_large).hexdigest(),
        },
    )
    assert reply.status_code == 413
    files = {**read_package(EXAMPLE).files, "padding.txt": b"x" * (10 * 1024**2)}
    assert upload(http, bundle(files)).status_code == 413
    rpc.submit.assert_not_called()
