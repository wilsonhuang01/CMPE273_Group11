"""Bounded, read-only operations data for the website's admin dashboard."""

import hmac
import json
import os
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import grpc

from compiler_optimizer.client import client_channel
from compiler_optimizer.runtime.security import is_loopback
from compiler_optimizer.shared.agents_rpc import AGENT_PORTS
from compiler_optimizer.shared.manifest import ContractError
from compiler_optimizer.shared.v1 import contracts_pb2 as pb
from compiler_optimizer.shared.v1 import contracts_pb2_grpc as rpc
from compiler_optimizer.web.adapter import APIError

RECENT_CALLS = 50
DEV_AGENT_TOKEN = "optimizer-agent-dev-token-change-me-0001"


def access_denial(request):
    if request.headers.get("sec-fetch-site") == "cross-site":
        return 403
    password = os.getenv("WEB_ADMIN_PASSWORD")
    if password:
        expected = b"Basic " + b64encode(f"admin:{password}".encode())
        authorization = request.headers.getlist("authorization")
        if len(authorization) == 1 and hmac.compare_digest(authorization[0].encode(), expected):
            return None
        return 401
    if (
        is_loopback(os.getenv("WEB_HOST", "127.0.0.1"))
        and request.client
        and is_loopback(request.client.host)
        and is_loopback(request.url.hostname or "")
        and not any(key == "forwarded" or key.startswith("x-forwarded-") for key in request.headers)
    ):
        return None
    return 404


class AdminReader:
    def __init__(self, adapter):
        self.adapter = adapter
        configured = os.getenv("AGENT_ENDPOINTS")
        self.endpoints = (
            json.loads(configured)
            if configured
            else {
                role: f"127.0.0.1:{os.getenv(f'AGENT_{role.upper()}_PORT', str(port))}"
                for role, port in AGENT_PORTS.items()
            }
        )
        if not isinstance(self.endpoints, dict) or set(self.endpoints) != set(AGENT_PORTS):
            raise ValueError("AGENT_ENDPOINTS must configure exactly six roles")
        self.agent_token = os.getenv("AGENT_API_TOKEN")
        self.agent_tls = os.getenv("AGENT_TLS", "true") == "true"
        self.agent_ca = Path(os.getenv("AGENT_CA_DIRECTORY", "var/agent-ca"))

    def recent_tasks(self):
        try:
            with self.adapter.client(4) as client:
                tasks = client.recent_tasks()
        except (APIError, grpc.RpcError):
            return None
        return [
            {
                "task_id": task.task_id,
                "status": task.status,
                "stage": task.stage,
                "accepted_at_ms": task.accepted_at_ms,
                "updated_at_ms": task.updated_at_ms,
                "execution_attempts": task.execution_attempts,
                "error_code": task.error_code,
            }
            for task in tasks
        ]

    def agent_calls(self, role, task_id):
        endpoint = self.endpoints[role]
        host = endpoint.rpartition(":")[0]
        token = self.agent_token or (DEV_AGENT_TOKEN if is_loopback(host) else "")
        metadata = (("authorization", f"Bearer {token}"),) if token else ()
        try:
            with client_channel(
                endpoint,
                tls=self.agent_tls,
                ca=self.agent_ca / f"{role}.crt" if self.agent_tls else None,
                token=token,
            ) as channel:
                return rpc.AgentServiceStub(channel).ListModelCalls(
                    pb.ModelCallsQuery(task_id=task_id), timeout=3, metadata=metadata
                )
        except (ContractError, grpc.RpcError, OSError):
            return None

    def snapshot(self, task_id):
        with ThreadPoolExecutor(max_workers=len(self.endpoints) + 1) as pool:
            tasks = pool.submit(self.recent_tasks)
            sources = {
                role: pool.submit(self.agent_calls, role, task_id) for role in self.endpoints
            }
        calls, unavailable = [], []
        truncated = False
        for role, source in sources.items():
            result = source.result()
            if result is None:
                unavailable.append(role)
                continue
            truncated = truncated or result.truncated
            for call in result.calls:
                calls.append(
                    {
                        "task_id": call.task_id,
                        "role": role,
                        "backend": call.backend,
                        "purpose": call.purpose,
                        "status": call.status,
                        "created_at_ms": call.created_at_ms,
                        "latency_ms": call.latency_ms if call.HasField("latency_ms") else None,
                        "input_tokens": call.input_tokens
                        if call.HasField("input_tokens")
                        else None,
                        "output_tokens": call.output_tokens
                        if call.HasField("output_tokens")
                        else None,
                        "stop_reason": call.stop_reason,
                    }
                )
        calls.sort(key=lambda call: call["created_at_ms"], reverse=True)
        if not task_id:
            truncated = truncated or len(calls) > RECENT_CALLS
            calls = calls[:RECENT_CALLS]
        return {
            "schema_version": 1,
            "tasks": tasks.result(),
            "calls": calls,
            "unavailable_agents": unavailable,
            "calls_truncated": truncated,
        }
