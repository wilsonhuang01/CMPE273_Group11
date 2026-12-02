"""Cloud deployment (actions T-W), tested without an AWS account.

Covers the parts that can be proven locally: internal TLS issuance and use over real gRPC,
the unauthenticated health check versus authenticated RPCs, TLS material injection, the
CloudWatch EMF bridge, worker drain and host identity, the release deploy logic and the
operator and acceptance tooling. AWS calls go to small fakes.
"""

import importlib.util
import json
import re
import socket
import sys
from concurrent import futures
from pathlib import Path

import grpc
import pytest

from compiler_optimizer.monitoring.cloudwatch import EmfPublisher
from compiler_optimizer.monitoring.metrics import Metrics
from compiler_optimizer.runtime.config import Settings
from compiler_optimizer.runtime.grpc_health import (
    NOT_SERVING,
    PUBLIC_METHODS,
    SERVING,
    check_health,
    decode_status,
    encode_status,
    health_handler,
)
from compiler_optimizer.runtime.health import Readiness
from compiler_optimizer.runtime.security import BearerAuth
from compiler_optimizer.runtime.tls_material import materialize
from compiler_optimizer.shared.agents_rpc import AGENT_NAMES
from compiler_optimizer.shared.fleet import HOST_FIELDS
from compiler_optimizer.shared.v1 import contracts_pb2 as pb
from compiler_optimizer.shared.v1 import contracts_pb2_grpc as rpc

ROOT = Path(__file__).resolve().parents[1]
ENVIRONMENT = ROOT / "infra" / "aws" / "environment"
TOKEN = "t" * 40


def load(name):
    sys.path.insert(0, str(ROOT / "tools"))
    spec = importlib.util.spec_from_file_location(name, ROOT / f"tools/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


infra = load("infra")
release = load("release")
operations = load("operations")
acceptance = load("acceptance")


def terraform(name):
    return (ENVIRONMENT / name).read_text()


# --- Terraform shape ---


def test_terraform_agent_roles_match_the_agent_services():
    roles = re.search(r"agent_roles\s*=\s*\[([^\]]+)\]", terraform("control_plane.tf")).group(1)
    assert tuple(re.findall(r'"([a-z]+)"', roles)) == AGENT_NAMES


def test_control_plane_has_no_docker_socket_and_runs_read_only_non_root():
    text = terraform("control_plane.tf")
    assert "docker.sock" not in text and "privileged" not in text
    assert "readonlyRootFilesystem = true" in text
    assert 'drop = ["ALL"]' in text
    assert '"10001:10001"' in text and '"10002:10002"' in text
    assert "assign_public_ip = false" in text
    assert "rollback = true" in text


def test_worker_hosts_block_instance_metadata_from_containers():
    text = terraform("workers.tf")
    assert 'http_tokens                 = "required"' in text
    assert "http_put_response_hop_limit = 1" in text
    assert "associate_public_ip_address = false" in text
    assert "EC2_INSTANCE_TERMINATING" in text and "EC2_INSTANCE_LAUNCHING" in text
    template = terraform("templates/worker-user-data.sh.tftpl")
    assert '"no-new-privileges": true' in template and '"icc": false' in template
    assert "ABANDON" in template and "complete-lifecycle-action" in template
    assert "WORKER_COMPILER_IMAGE=$COMPILER_IMAGE" in template
    assert "chmod 0640 /etc/compiler-worker/env" in template


def test_public_endpoint_is_restricted_and_never_open_to_the_internet():
    variables = terraform("variables.tf")
    assert 'cidr != "0.0.0.0/0"' in variables
    api = terraform("api.tf")
    assert "ELBSecurityPolicy-TLS13" in api
    assert '"/grpc.health.v1.Health/Check"' in api
    assert "drop_invalid_header_fields = true" in api


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_endpoint_only_environments_reach_the_apis_workers_need(environment):
    settings = json.loads((ROOT / f"infra/aws/config/{environment}.tfvars.json").read_text())
    assert not settings["enable_nat_gateway"]
    assert {"ssm", "autoscaling", "ecr.api", "ecr.dkr", "logs", "secretsmanager"} <= set(
        settings["interface_endpoints"]
    )


@pytest.mark.parametrize("environment", infra.ENVIRONMENTS)
def test_worker_types_are_not_burstable(environment):
    settings = json.loads((ROOT / f"infra/aws/config/{environment}.tfvars.json").read_text())
    assert not any(re.match(r"^t[0-9]", t) for t in settings["worker_instance_types"])


def test_every_alarm_names_an_action_for_the_operator():
    text = terraform("monitoring.tf")
    for description in re.findall(r'description = "([^"]+)"', text):
        assert len(description) > 30


def test_dockerfile_ships_wheels_and_a_pinned_rds_bundle():
    text = (ROOT / "Dockerfile").read_text()
    assert "/opt/wheels" in text and "rm -rf /wheels" not in text
    assert re.search(r"RDS_CA_SHA256=[0-9a-f]{64}", text)
    assert "/etc/ssl/certs/rds-global-bundle.pem" in text


# --- Internal TLS and the health check over real gRPC ---


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Coordinator(rpc.CoordinatorServiceServicer):
    def GetOptimizationResult(self, request, context):
        return pb.OptimizationResult(task_id=request.task_id, status="completed")


def serve(ready, credentials=None):
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=2),
        interceptors=(BearerAuth(TOKEN, PUBLIC_METHODS),),
    )
    rpc.add_CoordinatorServiceServicer_to_server(Coordinator(), server)
    server.add_generic_rpc_handlers((health_handler(ready),))
    port = free_port()
    if credentials:
        server.add_secure_port(f"127.0.0.1:{port}", credentials)
    else:
        server.add_insecure_port(f"127.0.0.1:{port}")
    server.start()
    return server, port


def test_health_check_is_public_but_every_other_rpc_needs_the_token():
    state = {"ready": True}
    server, port = serve(lambda: state["ready"])
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            assert check_health(channel)
            state["ready"] = False
            assert not check_health(channel)
            stub = rpc.CoordinatorServiceStub(channel)
            query = pb.OptimizationQuery(task_id="00000000-0000-4000-8000-000000000000")
            with pytest.raises(grpc.RpcError) as denied:
                stub.GetOptimizationResult(query, timeout=5)
            assert denied.value.code() == grpc.StatusCode.UNAUTHENTICATED
            reply = stub.GetOptimizationResult(
                query, timeout=5, metadata=(("authorization", "Bearer " + TOKEN),)
            )
            assert reply.status == "completed"
    finally:
        server.stop(0)


def test_health_check_reports_not_serving_when_readiness_fails():
    server, port = serve(lambda: 1 / 0)
    try:
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
            assert not check_health(channel)
    finally:
        server.stop(0)
    assert decode_status(encode_status(SERVING)) == SERVING
    assert decode_status(encode_status(NOT_SERVING)) == NOT_SERVING


def test_internal_certificates_secure_grpc_by_service_name(tmp_path):
    name = "coordinator.staging.cmpe273-optimizer.internal"
    ca, issued = infra.issue_internal_certificates({"coordinator": [name]})
    assert "PRIVATE KEY" not in ca
    credentials = grpc.ssl_server_credentials(
        (
            (
                issued["coordinator"]["private_key"].encode(),
                issued["coordinator"]["certificate"].encode(),
            ),
        )
    )
    server, port = serve(lambda: True, credentials)
    try:
        options = (("grpc.ssl_target_name_override", name),)
        trusted = grpc.ssl_channel_credentials(ca.encode())
        with grpc.secure_channel(f"127.0.0.1:{port}", trusted, options) as channel:
            assert check_health(channel)
        other_ca, _ = infra.issue_internal_certificates({"x": ["x.internal"]})
        untrusted = grpc.ssl_channel_credentials(other_ca.encode())
        with grpc.secure_channel(f"127.0.0.1:{port}", untrusted, options) as channel:
            with pytest.raises(grpc.RpcError):
                check_health(channel, timeout=3)
    finally:
        server.stop(0)


class FakeSecrets:
    def __init__(self, filled=()):
        self.values = {name: "old" for name in filled}
        self.puts = []

    def describe_secret(self, SecretId):
        return {"VersionIdsToStages": {"v": ["AWSCURRENT"]}} if SecretId in self.values else {}

    def put_secret_value(self, SecretId, SecretString, ClientRequestToken):
        self.values[SecretId] = SecretString
        self.puts.append(SecretId)


class FakeParameterStore:
    def __init__(self, values=None):
        self.values = dict(values or {})

    class exceptions:
        class ParameterNotFound(Exception):
            pass

    def put_parameter(self, Name, Value, **_):
        self.values[Name] = Value

    def get_parameter(self, Name):
        if Name not in self.values:
            raise self.exceptions.ParameterNotFound(Name)
        return {"Parameter": {"Value": self.values[Name]}}


TLS = {
    "ca_parameter": "/p/staging/internal-ca",
    "secrets": {
        "coordinator": "p/staging/internal-tls-coordinator",
        "agents": "p/staging/internal-tls-agents",
    },
    "server_names": {"coordinator": ["coordinator.ns"], "agents": ["performance.ns"]},
}


def fake_issue(names):
    return "CA", {k: {"certificate": "C", "private_key": "K"} for k in names}


def test_internal_tls_is_issued_once_and_reissued_only_on_rotation():
    secrets, ssm = FakeSecrets(), FakeParameterStore()
    assert infra.store_internal_tls(secrets, ssm, TLS, issue=fake_issue, log=lambda _: None)
    assert ssm.values["/p/staging/internal-ca"] == "CA"
    assert json.loads(secrets.values["p/staging/internal-tls-agents"]) == {
        "certificate": "C",
        "private_key": "K",
    }
    assert not infra.store_internal_tls(secrets, ssm, TLS, issue=fake_issue, log=lambda _: None)
    assert infra.store_internal_tls(
        secrets, ssm, TLS, force=True, issue=fake_issue, log=lambda _: None
    )
    assert len(secrets.puts) == 4


# --- TLS material from the environment ---

CERT = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
KEY = "-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----\n"


def test_pem_variables_become_private_files_and_leave_the_environment(tmp_path):
    env = materialize(
        {
            "TLS_MATERIAL_DIRECTORY": str(tmp_path / "tls"),
            "RPC_TLS_CERT_PEM": CERT,
            "RPC_TLS_KEY_PEM": KEY,
            "AGENT_CA_PEM": CERT,
            "OTHER": "kept",
        }
    )
    assert not any(name.endswith("_PEM") for name in env)
    assert env["OTHER"] == "kept"
    assert Path(env["RPC_TLS_KEY"]).read_text() == KEY
    assert Path(env["RPC_TLS_KEY"]).stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "tls").stat().st_mode & 0o777 == 0o700
    agents = Path(env["AGENT_CA_DIRECTORY"])
    assert sorted(p.stem for p in agents.iterdir()) == sorted(AGENT_NAMES)


@pytest.mark.parametrize(
    "extra",
    [
        {"RPC_TLS_KEY_PEM": CERT},
        {"RPC_TLS_CERT_PEM": "not pem"},
        {"COORDINATOR_CA_PEM": CERT, "COORDINATOR_CA": "/elsewhere.pem"},
    ],
)
def test_bad_or_conflicting_pem_material_is_refused(tmp_path, extra):
    with pytest.raises(ValueError):
        materialize({"TLS_MATERIAL_DIRECTORY": str(tmp_path), **extra})


def test_scheduler_settings_accept_an_injected_coordinator_ca(tmp_path):
    settings = Settings.from_env(
        "scheduler",
        {
            "TLS_MATERIAL_DIRECTORY": str(tmp_path),
            "COORDINATOR_CA_PEM": CERT,
            "COORDINATOR_TLS": "true",
            "COORDINATOR_ENDPOINT": "coordinator.ns:50051",
            "OPTIMIZER_API_TOKEN": TOKEN,
        },
    )
    assert settings.coordinator_ca.read_text() == CERT


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("WORKER_COMPILER_IMAGE", "cmpe273-arm:18"),
        ("CLOUDWATCH_METRICS", "prometheus"),
        ("METRICS_SERVICE", "bad service"),
    ],
)
def test_cloud_settings_are_validated(key, value):
    with pytest.raises(ValueError):
        Settings.from_env("worker", {key: value})


def test_worker_settings_take_a_digest_pinned_toolchain():
    image = "1.dkr.ecr.us-west-2.amazonaws.com/cmpe273-optimizer/compiler@sha256:" + "a" * 64
    settings = Settings.from_env("worker", {"WORKER_COMPILER_IMAGE": image})
    assert settings.worker_compiler_image == image


# --- CloudWatch EMF ---

PROMETHEUS = """# TYPE optimizer_tasks gauge
optimizer_tasks{{status="running"}} 2
optimizer_tasks{{status="completed"}} {completed}
# TYPE optimizer_retries_total counter
optimizer_retries_total{{reason="lease_expired"}} {retries}
# TYPE optimizer_unlisted gauge
optimizer_unlisted 7
"""


def test_emf_records_gauges_and_counter_deltas_with_bounded_dimensions():
    lines = []
    publisher = EmfPublisher(
        namespace="N",
        environment="staging",
        service="coordinator",
        write=lines.append,
        clock=lambda: 1,
    )
    publisher.publish(PROMETHEUS.format(completed=5, retries=3))
    publisher.publish(PROMETHEUS.format(completed=6, retries=7), {"DispatcherAlive": 1})
    records = [json.loads(line) for line in lines]
    names = {
        next(k for k in r if k[0].isupper() and k not in ("Environment", "Service"))
        for r in records
    }
    assert names == {"Tasks", "Retries", "DispatcherAlive"}
    retries = [r["Retries"] for r in records if "Retries" in r]
    assert retries == [0.0, 4.0]  # baseline, then the increase
    tasks = [r for r in records if "Tasks" in r and r["status"] == "completed"]
    assert [r["Tasks"] for r in tasks] == [5.0, 6.0]
    metric = tasks[0]["_aws"]["CloudWatchMetrics"][0]
    assert metric["Namespace"] == "N"
    assert metric["Dimensions"] == [["Environment", "status"]]


def test_emf_keeps_per_service_dimensions_for_readiness():
    readiness = Readiness("coordinator", {"rabbitmq": lambda: None})
    readiness.probe_once()
    lines = []
    publisher = EmfPublisher(
        namespace="N", environment="e", service="coordinator", write=lines.append
    )
    publisher.publish(Metrics(readiness=readiness).render().decode())
    records = {
        next(k for k in ("ServiceReady", "DependencyUp") if k in r): r
        for r in map(json.loads, lines)
    }
    assert records["DependencyUp"]["dependency"] == "rabbitmq"
    assert ["Environment", "Service", "dependency"] in records["DependencyUp"]["_aws"][
        "CloudWatchMetrics"
    ][0]["Dimensions"]
    assert records["ServiceReady"]["ServiceReady"] == 1.0


# --- Worker host identity and drain ---


def test_worker_profile_accepts_only_bounded_host_identity(tmp_path):
    from compiler_optimizer.shared import fleet
    from compiler_optimizer.workers.fleet import host_context

    path = tmp_path / "host.json"
    path.write_text(json.dumps({"instance_id": "i-1", "pool": "general", "secret": "no"}))
    assert host_context(path) == {"instance_id": "i-1", "pool": "general"}
    assert {"instance_type", "availability_zone", "cpu_model"} <= HOST_FIELDS
    source = Path(fleet.__file__).read_text()
    assert 'set(value) - {"host"}' in source


def test_drain_file_stops_a_worker_between_jobs(tmp_path):
    from compiler_optimizer.workers.fleet import DRAIN_FILE, WorkerExecutor

    executor = WorkerExecutor.__new__(WorkerExecutor)
    executor.root = tmp_path
    assert not executor.drain_requested()
    (tmp_path / DRAIN_FILE).touch()
    assert executor.drain_requested()


# --- infra settings ---


def test_api_and_alarm_settings_are_personal_and_optional(tmp_path):
    for environment in infra.ENVIRONMENTS:
        source = ROOT / f"infra/aws/config/{environment}.tfvars.json"
        (tmp_path / source.name).write_text(source.read_text())
    local = {
        "cost_owner": "team",
        "budget_alert_emails": ["a@example.com"],
        "api_allowed_cidrs": ["203.0.113.7/32"],
        "api_domain_name": "optimizer.example.com",
        "alarm_emails": ["a@example.com"],
    }
    (tmp_path / "local.tfvars.json").write_text(json.dumps(local))
    settings, _ = infra.load_settings("staging", tmp_path)
    assert settings["api_allowed_cidrs"] == ["203.0.113.7/32"]
    committed = json.loads((tmp_path / "staging.tfvars.json").read_text())
    committed["api_domain_name"] = "x.example.com"
    (tmp_path / "staging.tfvars.json").write_text(json.dumps(committed))
    with pytest.raises(infra.InfraError):
        infra.load_settings("staging", tmp_path)


def test_release_images_follow_the_pointer_and_default_to_empty():
    ssm = FakeParameterStore()
    assert infra.deployed_images(ssm, "staging") is None
    assert infra.release_images_argument(None) == '-var=release_images={"app":"","compiler":""}'
    ssm.values["/cmpe273-optimizer/staging/release"] = json.dumps(
        {"images": {"app": "r/app@sha256:1", "compiler": "r/compiler@sha256:2"}}
    )
    images = infra.deployed_images(ssm, "staging")
    assert json.loads(infra.release_images_argument(images).split("=", 2)[2]) == images


# --- release deploy ---

APP = "1.dkr.ecr.us-west-2.amazonaws.com/cmpe273-optimizer/app@sha256:" + "b" * 64


class FakeECS:
    def __init__(self, images):
        self.definitions = {
            f"td/{name}:1": {
                "family": f"f-{name}",
                "taskDefinitionArn": f"td/{name}:1",
                "containerDefinitions": [{"name": name, "image": image}],
                "cpu": "256",
                "memory": "512",
                "revision": 1,
                "status": "ACTIVE",
            }
            for name, image in images.items()
        }
        self.services = {
            name: {
                "serviceName": name,
                "taskDefinition": f"td/{name}:1",
                "desiredCount": 1,
                "runningCount": 1,
                "deployments": [
                    {
                        "status": "PRIMARY",
                        "rolloutState": "COMPLETED",
                        "taskDefinition": f"td/{name}:1",
                    }
                ],
            }
            for name in images
        }
        self.registered = []

    def describe_services(self, cluster, services):
        return {"services": [self.services[name] for name in services]}

    def describe_task_definition(self, taskDefinition):
        return {"taskDefinition": self.definitions[taskDefinition]}

    def register_task_definition(self, **request):
        assert "revision" not in request and "status" not in request
        arn = f"td/{request['family']}:2"
        self.definitions[arn] = request
        self.registered.append(request)
        return {"taskDefinition": {"taskDefinitionArn": arn}}

    def update_service(self, cluster, service, taskDefinition):
        current = self.services[service]
        current["taskDefinition"] = taskDefinition
        current["deployments"] = [
            {"status": "PRIMARY", "rolloutState": "COMPLETED", "taskDefinition": taskDefinition}
        ]


def test_deploy_rolls_only_services_on_another_image():
    ecs = FakeECS({"coordinator": "old@sha256:1", "scheduler": APP})
    rolled = release.roll_services(ecs, "c", ["coordinator", "scheduler"], APP, log=lambda _: None)
    assert rolled == ["coordinator"]
    assert ecs.registered[0]["containerDefinitions"][0]["image"] == APP
    assert ecs.registered[0]["cpu"] == "256"
    described = release.wait_rollout(
        ecs, "c", ["coordinator", "scheduler"], APP, sleep=lambda _: None
    )
    assert len(described) == 2


def test_a_failed_rollout_stops_the_deploy_and_unsteady_services_are_reported():
    def image_of(_):
        return True

    failed = {
        "serviceName": "coordinator",
        "desiredCount": 1,
        "runningCount": 1,
        "deployments": [{"status": "PRIMARY", "rolloutState": "FAILED", "taskDefinition": "x"}],
    }
    with pytest.raises(release.ReleaseError, match="rolled it back"):
        release.rollout_problems([failed], image_of)
    pending = {
        **failed,
        "runningCount": 0,
        "deployments": [
            {"status": "PRIMARY", "rolloutState": "IN_PROGRESS", "taskDefinition": "x"},
            {"status": "ACTIVE", "taskDefinition": "y"},
        ],
    }
    problems = release.rollout_problems([pending], lambda _: False)
    assert len(problems) == 3


def test_load_balancer_targets_must_all_be_healthy():
    class ELB:
        def describe_target_health(self, TargetGroupArn):
            return {
                "TargetHealthDescriptions": [
                    {"TargetHealth": {"State": "healthy"}},
                    {"TargetHealth": {"State": "unhealthy"}},
                ]
            }

    assert release.target_problems(ELB(), "", 2) == []
    assert release.target_problems(ELB(), "arn", 1) == []
    assert release.target_problems(ELB(), "arn", 2)


class FakeAutoScaling:
    def __init__(self, desired=1, statuses=("InProgress", "Successful")):
        self.desired, self.statuses = desired, list(statuses)
        self.started = []

    def describe_auto_scaling_groups(self, AutoScalingGroupNames):
        return {"AutoScalingGroups": [{"DesiredCapacity": self.desired}]}

    def start_instance_refresh(self, **request):
        self.started.append(request)
        return {"InstanceRefreshId": "r-1"}

    def describe_instance_refreshes(self, **_):
        return {"InstanceRefreshes": [{"Status": self.statuses.pop(0)}]}


def test_worker_refresh_keeps_capacity_and_skips_empty_fleets():
    empty = FakeAutoScaling(desired=0)
    assert release.refresh_workers(empty, "g").startswith("skipped")
    assert not empty.started
    fleet = FakeAutoScaling()
    assert release.refresh_workers(fleet, "g", sleep=lambda _: None).startswith("refreshed")
    assert fleet.started[0]["Preferences"]["MinHealthyPercentage"] == 100
    failing = FakeAutoScaling(statuses=("Failed",))
    with pytest.raises(release.ReleaseError):
        release.refresh_workers(failing, "g", sleep=lambda _: None)


def test_deploy_refuses_an_environment_applied_before_its_first_release():
    pointer = {
        "version": "0.1.0",
        "images": {"app": APP, "compiler": APP},
        "database_schema_version": 1,
    }
    config = {"schema_version": 3, "control_plane": {"release_ready": False}}

    class SSM(FakeParameterStore):
        def get_paginator(self, _):
            class Pages:
                def paginate(self, Name):
                    return [{"Parameters": [{"Version": 1, "Value": json.dumps(pointer)}]}]

            return Pages()

    ssm = SSM({"/cmpe273-optimizer/staging/environment": json.dumps(config)})
    with pytest.raises(release.ReleaseError, match="infra up"):
        release.deploy((ssm, None, None, None), "staging", log=lambda _: None)


# --- operations and acceptance ---

CONFIG = {
    "schema_version": 3,
    "control_plane": {"log_groups": {"coordinator": "/g"}, "api_endpoint": ""},
    "workers": {"log_group": "/w", "evidence_bucket": "b"},
    "operations": {
        "database_identifier": "p-staging-state",
        "database_subnets": "s",
        "data_security_group": "sg-1",
        "database_parameters": "pg",
        "secrets_kms_key": "k",
    },
    "retention": {"data_protection": "destroy"},
}


def environment():
    return operations.Environment("staging", session=object(), config=CONFIG)


def test_trace_refuses_anything_but_a_task_uuid():
    with pytest.raises(operations.OpsError):
        operations.trace(environment(), 'x" | display @message')


def test_point_in_time_restore_uses_a_separate_private_instance_with_its_own_login():
    method, request = operations.restore_request(environment(), "p-staging-state-restore-1")
    assert method == "restore_db_instance_to_point_in_time"
    assert request["UseLatestRestorableTime"] and request["ManageMasterUserPassword"]
    assert request["PubliclyAccessible"] is False
    assert request["DBInstanceIdentifier"].startswith("p-staging-state-restore-")
    method, request = operations.restore_request(environment(), "r", snapshot_id="snap")
    assert method == "restore_db_instance_from_db_snapshot"


def test_operations_without_a_public_endpoint_explain_how_to_add_one():
    with pytest.raises(operations.OpsError, match="api_allowed_cidrs"):
        operations.api_client(environment())


def test_restored_settings_point_only_the_database_elsewhere():
    from compiler_optimizer.runtime.service_check import restored_settings

    env = {
        "DATABASE_URL": "postgresql://optimizer_admin@live.rds:5432/optimizer?sslmode=verify-full",
        "DATABASE_SECRET_ID": "live",
    }
    settings = restored_settings(env, "restored.rds", "restored-secret")
    assert "@restored.rds:5432/optimizer?sslmode=verify-full" in settings.database_url
    assert settings.database_secret_id == "restored-secret"
    with pytest.raises(ValueError):
        restored_settings(env, "bad host/", "s")


def result(status="completed", report=None):
    return {"status": status, "report_json": json.dumps(report or {})}


def test_acceptance_detects_changed_duplicate_and_bypassed_decisions():
    first = {"a": result(), "b": result(), "c": result(), "d": None}
    second = {"a": result(), "b": result(status="failed"), "c": result()}
    first["c"] = result(
        report={"candidates": [{"id": "x", "selected": True, "reasons": ["verification_failed"]}]}
    )
    second["c"] = first["c"]
    problems = acceptance.check_tasks(
        first, second, {"a": 2}, 60, {"a": 5, "b": 5, "c": 5, "d": None}
    )
    text = "\n".join(problems)
    assert "a: 2 task_completed" in text
    assert "b: final result changed" in text
    assert "c: selected rejected" in text
    assert "d: not terminal" in text


def test_acceptance_targets_are_declared_for_every_scenario():
    targets = acceptance.load_targets()
    assert set(acceptance.ALL) - {"concurrency"} <= set(targets["scenarios"])
    summary = acceptance.latency_summary({"a": 10.0, "b": 20.0, "c": None})
    assert summary["count"] == 2 and summary["p50_seconds"] == 15.0


def test_acceptance_refuses_faults_without_confirmation_and_retained_environments(
    monkeypatch, capsys
):
    monkeypatch.setattr(acceptance, "Environment", lambda name: environment())
    assert acceptance.main(["coordinator-loss", "--env", "staging", "--no-upload"]) == 2
    assert "--i-understand-this-injects-faults" in capsys.readouterr().err
    retained = {**CONFIG, "retention": {"data_protection": "retain"}}
    monkeypatch.setattr(
        acceptance,
        "Environment",
        lambda name: operations.Environment("staging", session=object(), config=retained),
    )
    assert acceptance.main(["baseline", "--env", "staging"]) == 2
