"""HTTP boundary for the trusted-team optimizer demo."""

import asyncio
import hashlib
import json
from pathlib import Path

import grpc
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles

from compiler_optimizer.shared.bedrock_models import BEDROCK_MODELS, validate_bedrock_model
from compiler_optimizer.shared.manifest import ContractError
from compiler_optimizer.shared.strictness import unique_object, validate_policy_request
from compiler_optimizer.shared.transfer import MAX_PACKAGE_BYTES
from compiler_optimizer.web.adapter import Adapter, APIError, Settings, identifier
from compiler_optimizer.web.admin import AdminReader, access_denial
from compiler_optimizer.workers.package import read_package

MESSAGES = {
    "package_unavailable": (
        "The package payload is unavailable or expired. Re-upload the same saved package, "
        "then retry this submission identity."
    ),
    "invalid_request": "The request is invalid or exceeds a supported limit.",
    "example_not_found": "The example is not available.",
    "task_not_found": "The task was not found in this environment.",
    "unsupported_target": "Validated native capability is required for this target.",
    "idempotency_conflict": "This identity or package digest belongs to a different submission.",
    "download_unavailable": "This task has no requested download yet.",
    "backend_unavailable": "The optimizer or durable request ledger is unavailable.",
    "deadline_exceeded": "The RPC deadline expired. Retry using the same identity.",
    "integrity_error": "Backend evidence could not be verified.",
    "incompatible_backend": "The backend returned an unsupported response.",
    "internal_error": "The operation failed. Preserve the submission identity when retrying.",
    "rate_limited": "The web service is busy. Retry this operation later.",
    "not_found": "The requested page or resource does not exist.",
    "model_selection_unavailable": "Bedrock model selection is unavailable for this coordinator.",
}

# The page loads only its own module scripts and stylesheet (no inline code), so every
# response can forbid everything else, including framing by other sites.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def map_error(error):
    if isinstance(error, APIError):
        return error
    if isinstance(error, grpc.RpcError):
        mapping = {
            grpc.StatusCode.INVALID_ARGUMENT: (400, "invalid_request", False),
            grpc.StatusCode.NOT_FOUND: (404, "task_not_found", False),
            grpc.StatusCode.ALREADY_EXISTS: (409, "idempotency_conflict", False),
            grpc.StatusCode.DEADLINE_EXCEEDED: (504, "deadline_exceeded", True),
            grpc.StatusCode.FAILED_PRECONDITION: (502, "incompatible_backend", False),
            grpc.StatusCode.DATA_LOSS: (502, "integrity_error", False),
        }
        status, code, retryable = mapping.get(error.code(), (503, "backend_unavailable", True))
        return APIError(status, code, retryable=retryable)
    if isinstance(error, ContractError):
        if "budget exceeded" in str(error):
            return APIError(413, "invalid_request")
        return APIError(502, "integrity_error")
    if isinstance(error, (ValueError, KeyError, TypeError, AttributeError)):
        return APIError(502, "incompatible_backend")
    return APIError(500, "internal_error", retryable=True)


class DownloadResponse(FileResponse):
    def __init__(self, path, context, filename):
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        super().__init__(
            path,
            filename=filename,
            media_type="application/zip",
            headers={"Cache-Control": "no-store", "X-Content-SHA256": digest},
        )
        self.context = context

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.context.__exit__(None, None, None)


def create_app(adapter=None):
    adapter = adapter or Adapter(Settings.from_env())
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    active = 0

    @app.middleware("http")
    async def boundary(request, call_next):
        nonlocal active
        if request.url.path == "/healthz":
            # Liveness for load balancers and ECS: never queued behind the RPC limit.
            return await call_next(request)
        if active >= 8:
            response = error_response(APIError(429, "rate_limited", retryable=True), request)
            response.headers["Cache-Control"] = "no-store"
            response.headers.update(SECURITY_HEADERS)
            return response
        active += 1
        try:
            response = await call_next(request)
        except Exception as error:
            response = error_response(map_error(error), request)
        finally:
            active -= 1
        response.headers["Cache-Control"] = "no-store"
        response.headers.update(SECURITY_HEADERS)
        return response

    def error_response(error, request):
        task_id = request.path_params.get("task_id")
        try:
            if task_id:
                identifier(task_id)
        except APIError:
            task_id = None
        return JSONResponse(
            {
                "schema_version": 1,
                "error": {
                    "code": error.code,
                    "message": MESSAGES[error.code],
                    "retryable": error.retryable,
                    "request_id": getattr(request.state, "request_id", None),
                    "task_id": task_id,
                },
            },
            status_code=error.status,
            headers={"Retry-After": "2"} if error.retryable else {},
        )

    @app.exception_handler(APIError)
    async def api_error(request, error):
        return error_response(error, request)

    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        if error.status_code == 404:
            return error_response(APIError(404, "not_found"), request)
        return error_response(APIError(400, "invalid_request"), request)

    @app.get("/")
    def index():
        return FileResponse(Path(__file__).parent / "static/index.html")

    def admin_denial(request):
        status = access_denial(request)
        if status:
            headers = (
                {"WWW-Authenticate": 'Basic realm="Optimizer admin", charset="UTF-8"'}
                if status == 401
                else {}
            )
            return Response(status_code=status, headers=headers)
        return None

    @app.get("/admin")
    def admin_page(request: Request):
        denial = admin_denial(request)
        if denial is not None:
            return denial
        return FileResponse(Path(__file__).parent / "admin.html")

    @app.get("/api/v1/admin")
    def admin_snapshot(request: Request):
        denial = admin_denial(request)
        if denial is not None:
            return denial
        if (
            set(request.query_params) - {"task_id"}
            or len(request.query_params.getlist("task_id")) > 1
        ):
            raise APIError(400, "invalid_request")
        task_id = request.query_params.get("task_id")
        return AdminReader(adapter).snapshot(identifier(task_id) if task_id is not None else "")

    @app.get("/api/v1/admin/bedrock-model")
    def admin_model(request: Request):
        denial = admin_denial(request)
        if denial is not None:
            return denial
        with adapter.client(4) as client:
            setting = client.bedrock_model()
        return {
            "model_id": setting.model_id,
            "selectable": setting.selectable,
            "models": BEDROCK_MODELS,
        }

    @app.put("/api/v1/admin/bedrock-model")
    async def save_admin_model(request: Request):
        denial = admin_denial(request)
        if denial is not None:
            return denial
        origin = request.headers.get("origin")
        if (
            (origin is not None and origin != str(request.base_url).rstrip("/"))
            or request.headers.get("content-type", "").split(";")[0] != "application/json"
            or request.query_params
        ):
            raise APIError(400, "invalid_request")
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 512:
                raise APIError(413, "invalid_request")
        try:
            body = json.loads(data, object_pairs_hook=unique_object)
            if not isinstance(body, dict) or set(body) != {"model_id"}:
                raise ValueError()
            validate_bedrock_model(body["model_id"])
        except (ValueError, ContractError, RecursionError):
            raise APIError(400, "invalid_request") from None

        def save():
            with adapter.client(4) as client:
                try:
                    return client.set_bedrock_model(body["model_id"]).model_id
                except grpc.RpcError as error:
                    if error.code() == grpc.StatusCode.FAILED_PRECONDITION:
                        raise APIError(409, "model_selection_unavailable") from None
                    raise

        return {"model_id": await run_in_threadpool(save)}

    @app.get("/example-package.zip")
    def example_package():
        example_id = "sum-array-unused-variables"
        package = read_package(adapter.example_path(example_id))
        return Response(
            package.package_bundle,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{example_id}.zip"'},
        )

    @app.get("/tasks/{task_id}")
    def task_page(task_id: str):
        identifier(task_id)
        return index()

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    @app.get("/healthz")
    def healthy():
        # The process serves HTTP. Readiness (backend, ledger, capability) is /readyz.
        return {"schema_version": 1, "alive": True}

    @app.get("/readyz")
    def ready():
        catalog = adapter.list_examples()
        available = all(item["ready"] for item in catalog["examples"])
        if not available:
            raise APIError(503, "backend_unavailable", retryable=True)
        return {"schema_version": 1, "ready": True}

    @app.get("/api/v1/examples")
    def examples():
        return adapter.list_examples()

    @app.post("/api/v1/tasks")
    async def submit(request: Request):
        origin = request.headers.get("origin")
        if (
            (origin is not None and origin != str(request.base_url).rstrip("/"))
            or request.headers.get("sec-fetch-site") == "cross-site"
            or request.headers.get("content-type", "").split(";")[0] != "application/json"
            or request.query_params
        ):
            raise APIError(400, "invalid_request")
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 4096:
                raise APIError(413, "invalid_request")
        try:
            body = json.loads(data, object_pairs_hook=unique_object)
            if (
                not isinstance(body, dict)
                or set(body) - {"strictness_policy", "strictness_criteria"}
                not in (
                    {"schema_version", "request_id", "example_id", "example_sha256", "target"},
                    {
                        "schema_version",
                        "request_id",
                        "package_reference",
                        "package_sha256",
                        "target",
                    },
                )
                or type(body["schema_version"]) is not int
                or body["schema_version"] != 1
                or not all(
                    isinstance(body[k], str)
                    for k in body
                    if k not in {"schema_version", "strictness_criteria"}
                )
            ):
                raise ValueError()
            if "strictness_criteria" in body and body.get("strictness_policy") != "custom":
                raise ValueError()
            if "strictness_policy" in body and not body["strictness_policy"]:
                raise ValueError()
            validate_policy_request(
                body.get("strictness_policy", ""), body.get("strictness_criteria")
            )
            identifier(body["request_id"])
            import re

            if "package_reference" in body:
                identifier(body["package_reference"])
            digest = body.get("package_sha256", body.get("example_sha256"))
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError()
            if body["target"] not in {"linux-aarch64", "linux-x86_64"}:
                raise ValueError()
        except (ValueError, TypeError, RecursionError):
            raise APIError(400, "invalid_request") from None
        request.state.request_id = body["request_id"]
        receipt = await run_in_threadpool(adapter.submit, body)
        return JSONResponse(receipt, status_code=202, headers={"Location": receipt["status_url"]})

    @app.post("/api/v1/packages")
    async def upload_package(request: Request):
        import re

        origin = request.headers.get("origin")
        if (
            (origin is not None and origin != str(request.base_url).rstrip("/"))
            or request.headers.get("sec-fetch-site") == "cross-site"
            or request.headers.get("content-type", "").split(";")[0] != "application/zip"
            or request.query_params
        ):
            raise APIError(400, "invalid_request")
        upload_id = identifier(request.headers.get("x-upload-id", ""))
        digest = request.headers.get("x-package-sha256", "")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise APIError(400, "invalid_request")
        declared = request.headers.get("content-length")
        if declared is not None:
            if not declared.isdigit():
                raise APIError(400, "invalid_request")
            if int(declared) > MAX_PACKAGE_BYTES:
                raise APIError(413, "invalid_request")
        data = bytearray()
        try:
            async with asyncio.timeout(30):
                async for chunk in request.stream():
                    if len(data) + len(chunk) > MAX_PACKAGE_BYTES:
                        raise APIError(413, "invalid_request")
                    data.extend(chunk)
        except TimeoutError:
            raise APIError(504, "deadline_exceeded", retryable=True) from None
        if declared is not None and int(declared) != len(data):
            raise APIError(400, "invalid_request")
        receipt = await run_in_threadpool(adapter.upload_package, upload_id, digest, bytes(data))
        return JSONResponse(receipt, status_code=201)

    @app.post("/api/v1/tasks/{task_id}/stop")
    async def stop_task(task_id: str, request: Request):
        origin = request.headers.get("origin")
        if (
            (origin is not None and origin != str(request.base_url).rstrip("/"))
            or request.headers.get("sec-fetch-site") == "cross-site"
            or request.query_params
            or request.headers.get("content-length", "0") != "0"
            or request.headers.get("transfer-encoding")
        ):
            raise APIError(400, "invalid_request")
        return await run_in_threadpool(adapter.stop_task, task_id)

    @app.get("/api/v1/tasks/{task_id}")
    def task(task_id: str, request: Request):
        if request.query_params:
            raise APIError(400, "invalid_request")
        return adapter.get_task(task_id)

    @app.get("/api/v1/tasks/{task_id}/download")
    def download(task_id: str, request: Request):
        if set(request.query_params) - {"kind"} or len(request.query_params.getlist("kind")) > 1:
            raise APIError(400, "invalid_request")
        kind = request.query_params.get("kind", "bundle")
        context = adapter.download(task_id, kind)
        path = context.__enter__()
        try:
            return DownloadResponse(path, context, f"task-{task_id}-{kind}.zip")
        except BaseException:
            context.__exit__(None, None, None)
            raise

    return app
