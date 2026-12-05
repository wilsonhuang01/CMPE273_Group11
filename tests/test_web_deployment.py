"""The web frontend on AWS (web.tf) and complete teardown, tested without an AWS account."""

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from compiler_optimizer.web.__main__ import prepare_environment  # noqa: E402
from compiler_optimizer.web.adapter import Adapter, Settings  # noqa: E402
from compiler_optimizer.web.app import create_app  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ENVIRONMENT = ROOT / "infra" / "aws" / "environment"
CERTIFICATE = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"


def load(name):
    sys.path.insert(0, str(ROOT / "tools"))
    spec = importlib.util.spec_from_file_location(name, ROOT / f"tools/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


infra = load("infra")
operations = load("operations")
teardown = load("teardown")


def terraform(name):
    return (ENVIRONMENT / name).read_text()


# --- Web process start-up on ECS ---


def test_injected_ca_and_capability_become_private_files(tmp_path):
    record = {"native_capability": {"target": "linux-aarch64"}}
    env = prepare_environment(
        {
            "WEB_OPTIMIZER_CA_PEM": CERTIFICATE,
            "WEB_CAPABILITY_JSON": json.dumps(record),
            "TLS_MATERIAL_DIRECTORY": str(tmp_path / "tls"),
            "WEB_RUNTIME_DIRECTORY": str(tmp_path / "web"),
        }
    )
    assert "WEB_OPTIMIZER_CA_PEM" not in env and "WEB_CAPABILITY_JSON" not in env
    assert Path(env["WEB_OPTIMIZER_CA"]).read_text() == CERTIFICATE
    assert json.loads(Path(env["WEB_CAPABILITY_FILE"]).read_text()) == record
    assert Path(env["WEB_CAPABILITY_FILE"]).stat().st_mode & 0o777 == 0o600


def test_placeholder_capability_selects_no_record(tmp_path):
    env = prepare_environment(
        {
            "WEB_CAPABILITY_JSON": "pending: run ./project ops web-capability",
            "WEB_RUNTIME_DIRECTORY": str(tmp_path),
        }
    )
    assert "WEB_CAPABILITY_FILE" not in env and "WEB_CAPABILITY_JSON" not in env


def test_capability_value_and_file_together_are_refused(tmp_path):
    with pytest.raises(ValueError):
        prepare_environment({"WEB_CAPABILITY_JSON": "{}", "WEB_CAPABILITY_FILE": "x.json"})


def test_examples_directory_follows_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_EXAMPLES_DIRECTORY", str(tmp_path))
    assert Settings.from_env().example == tmp_path / "sum-array"


def test_liveness_answers_while_the_backend_is_unavailable(tmp_path):
    adapter = Adapter(
        Settings(endpoint="127.0.0.1:9", ledger=tmp_path / "ledger.sqlite3"),
        client_factory=lambda timeout: (_ for _ in ()).throw(OSError("down")),
    )
    client = TestClient(create_app(adapter), raise_server_exceptions=False)
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code >= 500


# --- Terraform shape ---


def test_web_service_runs_one_hardened_private_task():
    text = terraform("web.tf")
    assert 'entryPoint             = ["python", "-m", "compiler_optimizer.web"]' in text
    assert "readonlyRootFilesystem = true" in text and 'drop = ["ALL"]' in text
    assert '"10001:10001"' in text and "assign_public_ip = false" in text
    # One SQLite writer: the old task stops before a new one starts.
    assert "desired_count          = local.release_ready ? 1 : 0" in text
    assert "deployment_minimum_healthy_percent = 0" in text
    assert "deployment_maximum_percent         = 100" in text
    assert "rollback = true" in text
    assert "docker.sock" not in text and "privileged" not in text


def test_web_reaches_the_coordinator_with_tls_and_injected_secrets_only():
    text = terraform("web.tf")
    assert 'WEB_OPTIMIZER_TLS       = "true"' in text
    assert "WEB_OPTIMIZER_ENDPOINT  = local.coordinator_rpc" in text
    secrets = re.findall(r'\{ name = "([A-Z_]+)", valueFrom', text)
    assert secrets == [
        "OPTIMIZER_API_TOKEN",
        "WEB_OPTIMIZER_CA_PEM",
        "WEB_CAPABILITY_JSON",
        # The admin dashboard: HTTP Basic password and read-only agent RPCs.
        "WEB_ADMIN_PASSWORD",
        "AGENT_API_TOKEN",
        "AGENT_CA_PEM",
    ]
    assert (
        '"WEB_ADMIN_PASSWORD", valueFrom = aws_secretsmanager_secret.service["web-admin-p' in text
    )
    assert "AGENT_ENDPOINTS = local.agent_endpoints" in text
    main = terraform("main.tf")
    assert 'web         = ["optimizer-api-token", "agent-api-token", "web-admin-password"]' in main
    assert 'web-admin-password     = "' in main
    assert 'for source in ["coordinator", "web"]' in terraform("security.tf")
    assert '"coordinator-grpc-from-${source}"' in terraform("security.tf")
    assert '["scheduler", "worker", "web"]' in terraform("security.tf")


def test_web_load_balancer_is_https_with_liveness_checks_and_a_rate_limit():
    text = terraform("web.tf")
    assert "ELBSecurityPolicy-TLS13" in text and "drop_invalid_header_fields = true" in text
    assert 'status_code = "HTTP_301"' in text
    assert 'path                = "/healthz"' in text
    assert "rate_based_statement" in text and 'aggregate_key_type    = "IP"' in text
    assert "resource_arn = aws_lb.web[0].arn" in text


def test_web_ledger_is_encrypted_at_rest_and_in_transit():
    text = terraform("web.tf")
    assert "encrypted        = true" in text and "kms_key_id       = aws_kms_key.data.arn" in text
    assert 'transit_encryption = "ENABLED"' in text
    assert '"aws:SecureTransport"' in text


def test_web_alarms_name_an_action_for_the_operator():
    for description in re.findall(r'alarm_description\s+= "([^"]+)"', terraform("web.tf")):
        assert len(description) > 30


def test_dockerfile_ships_the_database_driver_the_frontend_and_its_examples():
    text = (ROOT / "Dockerfile").read_text()
    extras = re.search(r"ARG PACKAGE_EXTRAS=(\S+)", text).group(1).split(",")
    assert {"bedrock", "postgres", "web"} <= set(extras)
    assert "COPY examples/ /opt/compiler-optimizer/examples/" in text
    assert "!examples/**" in (ROOT / ".dockerignore").read_text()


def test_web_settings_are_personal_and_optional(tmp_path):
    for environment in infra.ENVIRONMENTS:
        source = ROOT / f"infra/aws/config/{environment}.tfvars.json"
        (tmp_path / source.name).write_text(source.read_text())
    local = {
        "cost_owner": "team",
        "budget_alert_emails": ["a@example.com"],
        "web_domain_name": "optimizer.example.com",
        "web_hosted_zone_id": "Z123",
        "web_allowed_cidrs": ["0.0.0.0/0"],
    }
    (tmp_path / "local.tfvars.json").write_text(json.dumps(local))
    settings, _ = infra.load_settings("staging", tmp_path)
    assert settings["web_domain_name"] == "optimizer.example.com"


# --- Capability record ---


CONFIG = {
    "control_plane": {
        "cluster": "cmpe273-optimizer-staging",
        "coordinator_rpc": "coordinator.staging.cmpe273-optimizer.internal:50051",
    },
    "workers": {"target": "linux-aarch64"},
    "web": {
        "url": "https://optimizer.example.com",
        "capability_parameter": "/cmpe273-optimizer/staging/web-capability",
    },
}
RELEASE = {
    "version": "0.2.0",
    "source_revision": "a" * 40,
    "images": {"compiler": "1.dkr.ecr.us-west-2.amazonaws.com/x/compiler@sha256:" + "b" * 64},
}
SMOKE = {"health": "SERVING", "status": "completed", "task_id": "t", "seconds": 42.0}


class Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda **kwargs: self.calls.append((name, kwargs))


class FakeEnvironment:
    name = "staging"

    def __init__(self, config=CONFIG):
        self.config = config
        self.clients = {"ssm": Recorder(), "ecs": Recorder()}

    def client(self, name):
        return self.clients[name]

    def release(self):
        return RELEASE


def test_published_record_enables_the_real_adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(operations, "OPS", tmp_path)
    env = FakeEnvironment()
    result = operations.publish_web_capability(env, run_smoke=lambda _: SMOKE)
    assert result["submissions"] == "enabled"
    (name, put), (_, update) = env.clients["ssm"].calls[0], env.clients["ecs"].calls[0]
    assert name == "put_parameter" and put["Name"] == CONFIG["web"]["capability_parameter"]
    assert update == {
        "cluster": "cmpe273-optimizer-staging",
        "service": "web",
        "forceNewDeployment": True,
    }
    record = tmp_path / "record.json"
    record.write_text(put["Value"])
    settings = Settings(
        endpoint=CONFIG["control_plane"]["coordinator_rpc"], tls=True, capability=record
    )
    assert Adapter(settings).capability() == "linux-aarch64"
    # The record is bound to its endpoint: another coordinator does not inherit it.
    other = Settings(endpoint="127.0.0.1:50052", tls=True, capability=record)
    assert Adapter(other).capability() is None


@pytest.mark.parametrize(
    "smoke", [{**SMOKE, "health": "NOT_SERVING"}, {**SMOKE, "status": "failed"}]
)
def test_capability_needs_a_completed_task_on_a_serving_coordinator(smoke):
    env = FakeEnvironment()
    with pytest.raises(operations.OpsError):
        operations.publish_web_capability(env, run_smoke=lambda _: smoke)
    assert env.clients["ssm"].calls == []


def test_withdrawing_restores_the_placeholder():
    env = FakeEnvironment()
    result = operations.publish_web_capability(env, withdraw=True)
    assert result["submissions"] == "disabled"
    assert env.clients["ssm"].calls[0][1]["Value"] == operations.WEB_CAPABILITY_PENDING


def test_capability_without_a_frontend_explains_how_to_add_one():
    with pytest.raises(operations.OpsError, match="web_domain_name"):
        operations.publish_web_capability(FakeEnvironment({**CONFIG, "web": {}}), withdraw=True)


# --- Teardown ---


class Paginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kwargs):
        pages = self.pages(**kwargs) if callable(self.pages) else self.pages
        return iter(pages)


class Missing(Exception):
    pass


class FakeClient:
    """Paginators from ``pages``; every other call is recorded."""

    def __init__(self, pages=None, results=None):
        self.pages, self.results, self.calls = pages or {}, results or {}, []
        self.exceptions = type(
            "E",
            (),
            {
                "NoSuchBucket": Missing,
                "RepositoryNotFoundException": Missing,
                "ParameterNotFound": Missing,
                "ResourceNotFoundException": Missing,
            },
        )

    def get_paginator(self, name):
        return Paginator(self.pages[name])

    def __getattr__(self, name):
        def call(**kwargs):
            self.calls.append((name, kwargs))
            result = self.results.get(name)
            if isinstance(result, Exception):
                raise result
            return result(**kwargs) if callable(result) else result

        return call


def test_repositories_are_emptied_by_unique_digest():
    def images(repositoryName):
        if not repositoryName.endswith("/app"):
            raise Missing()
        return [{"imageIds": [{"imageDigest": f"sha256:{i % 150}"} for i in range(300)]}]

    ecr = FakeClient({"list_images": images})
    assert teardown.empty_repositories(ecr, log=lambda _: None) == 150
    deleted = [len(kwargs["imageIds"]) for name, kwargs in ecr.calls]
    assert deleted == [100, 50]


def test_buckets_lose_every_version_and_delete_marker():
    versions = [{"Key": f"k{i}", "VersionId": str(i)} for i in range(1500)]
    s3 = FakeClient(
        {"list_object_versions": [{"Versions": versions, "DeleteMarkers": versions[:10]}]}
    )
    assert teardown.empty_bucket(s3, "b", log=lambda _: None) == 1510
    assert [len(k["Delete"]["Objects"]) for _, k in s3.calls] == [1000, 510]


def test_release_task_definitions_are_deregistered_then_deleted():
    def listing(familyPrefix, status):
        assert familyPrefix == "cmpe273-optimizer-staging"
        return [{"taskDefinitionArns": [f"{status}-{i}" for i in range(6)]}]

    ecs = FakeClient({"list_task_definitions": listing})
    assert teardown.remove_task_definitions(ecs, "cmpe273-optimizer-staging", log=print) == 12
    names = [name for name, _ in ecs.calls]
    assert names.count("deregister_task_definition") == 6
    assert names.count("delete_task_definitions") == 2


def test_only_the_projects_manual_snapshots_are_deleted():
    rds = FakeClient(
        {
            "describe_db_snapshots": [
                {
                    "DBSnapshots": [
                        {"DBSnapshotIdentifier": "cmpe273-optimizer-staging-1"},
                        {"DBSnapshotIdentifier": "other", "DBInstanceIdentifier": "other-db"},
                        {
                            "DBSnapshotIdentifier": "x",
                            "DBInstanceIdentifier": "cmpe273-optimizer-staging",
                        },
                    ]
                }
            ]
        }
    )
    removed = teardown.delete_manual_snapshots(rds, "cmpe273-optimizer-staging", log=print)
    assert removed == ["cmpe273-optimizer-staging-1", "x"]


class FakeSession:
    def __init__(self, clients):
        self.clients = clients

    def client(self, name):
        return self.clients[name]


def test_leftovers_skip_pending_key_deletions_and_the_kept_state():
    key = "arn:aws:kms:us-west-2:1:key/abc"
    tagged = [
        key,
        "arn:aws:s3:::state-bucket",
        "arn:aws:dynamodb:us-west-2:1:table/locks",
        "arn:aws:s3:::cmpe273-optimizer-evidence-1-us-west-2",
    ]
    empty = {"describe_log_groups": [{"logGroups": []}]}
    session = FakeSession(
        {
            "resourcegroupstaggingapi": FakeClient(
                {
                    "get_resources": [
                        {"ResourceTagMappingList": [{"ResourceARN": a} for a in tagged]}
                    ]
                }
            ),
            "kms": FakeClient(
                results={
                    "describe_key": lambda KeyId: {"KeyMetadata": {"KeyState": "PendingDeletion"}}
                }
            ),
            "ecr": FakeClient({"describe_repositories": [{"repositories": []}]}),
            "ssm": FakeClient(
                {
                    "get_parameters_by_path": [
                        {"Parameters": [{"Name": "/cmpe273-optimizer/staging/release"}]}
                    ]
                }
            ),
            "logs": FakeClient(empty),
            "rds": FakeClient({"describe_db_snapshots": [{"DBSnapshots": []}]}),
        }
    )
    found = teardown.leftovers(session, {"bucket": "state-bucket", "dynamodb_table": "locks"})
    assert found == {
        "tagged": ["arn:aws:s3:::cmpe273-optimizer-evidence-1-us-west-2"],
        "ssm_parameters": ["/cmpe273-optimizer/staging/release"],
    }


def test_destroy_all_and_leftovers_are_launcher_commands():
    assert {"destroy-all", "leftovers"} <= set(infra.COMMANDS)


def test_published_environment_document_leaves_room_under_the_ssm_limit():
    # Measured 8,430 characters with a larger web section; SSM allows 8,192.
    text = terraform("outputs.tf")
    start = text.index("    web = {")
    web = text[start : text.index("\n    }", start)]
    assert "url" in web and "capability_parameter" in web
    for removed in ("target_group_arn", "load_balancer_dns", "allowed_cidrs", "rate_limit"):
        assert removed not in web


@pytest.mark.parametrize("name", ["control_plane.tf", "web.tf"])
def test_scratch_volumes_are_prepared_before_the_non_root_service_starts(name):
    text = terraform(name)
    init = text[text.index('name                   = "volume-init"') :]
    init = init[: init.index("\n    },")]
    assert "essential              = false" in init and 'user                   = "0"' in init
    assert "chmod 1777 /tmp" in init
    assert "capabilities = { drop = local.init_drop_capabilities }" in init and "add =" not in init
    kept = {"CHOWN", "FOWNER"}
    plane = terraform("control_plane.tf")
    dropped = set(
        re.findall(r'"([A-Z_]+)"', plane[plane.index("init_drop_capabilities = [") :].split("]")[0])
    )
    docker_defaults = {
        "AUDIT_WRITE", "CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "MKNOD",
        "NET_BIND_SERVICE", "NET_RAW", "SETFCAP", "SETGID", "SETPCAP", "SETUID", "SYS_CHROOT",
    }  # fmt: skip
    assert docker_defaults - dropped == kept
    assert '{ containerName = "volume-init", condition = "SUCCESS" }' in text
    # The service container itself keeps every restriction.
    assert 'drop = ["ALL"] }' in text and "readonlyRootFilesystem = true" in text


def test_operator_clients_stay_within_the_per_rpc_limit():
    from compiler_optimizer.shared.transfer import MAX_TRANSFER_SECONDS

    assert operations.OPERATOR_RPC_SECONDS < MAX_TRANSFER_SECONDS
    text = (ROOT / "tools/operations.py").read_text()
    assert not re.search(r"api_client\(env, timeout=\d", text)


def test_staging_agents_call_a_model_their_role_may_invoke():
    from fnmatch import fnmatch

    from compiler_optimizer.agents.model import ModelConfig

    staging = json.loads((ROOT / "infra/aws/config/staging.tfvars.json").read_text())
    assert staging["enable_bedrock"] is True
    model_id = staging["bedrock_model_id"]
    config = ModelConfig.from_env(
        {"MODEL_PROVIDER": "bedrock", "MODEL_ID": model_id, "MODEL_REGION": staging["region"]}
    )
    assert config.enabled and config.model_id == model_id
    # The agents' IAM policy covers the inference profile and the model it routes to.
    variables = terraform("variables.tf")
    start = variables.index('variable "bedrock_model_patterns"')
    patterns = re.findall(r'"(arn:aws:bedrock:[^"]+)"', variables[start : start + 600])
    region = staging["region"]
    if re.match(r"(us|eu|apac|global)\.", model_id):
        # A cross-region inference profile and the foundation model it routes to.
        profile = f"arn:aws:bedrock:{region}:761018878812:inference-profile/{model_id}"
        assert any(fnmatch(profile, p) for p in patterns)
        model_id = model_id.split(".", 1)[1]
    model = f"arn:aws:bedrock:{region}::foundation-model/{model_id}"
    assert any(fnmatch(model, p) for p in patterns)
    assert "MODEL_ID          = var.enable_bedrock ? var.bedrock_model_id" in terraform(
        "control_plane.tf"
    )
    assert "enable_bedrock needs bedrock_model_id" in terraform("main.tf")


def test_model_agents_get_enough_time_from_the_coordinator():
    from compiler_optimizer.agents.model import ModelConfig

    plane = terraform("control_plane.tf")
    match = re.search(r'AGENT_TIMEOUT_SECONDS\s*=\s*var\.enable_bedrock \? "(\d+)" : "15"', plane)
    assert match, "the coordinator must raise its agent deadline when Bedrock is on"
    budget = int(match.group(1))
    # One full model call plus a repair attempt, within the coordinator's 120 s ceiling.
    assert 2 * ModelConfig().timeout_seconds <= budget + 10 and budget <= 120


def test_rate_limit_leaves_room_for_several_open_pages_per_ip():
    variables = terraform("variables.tf")
    start = variables.index('variable "web_rate_limit"')
    limit = int(re.search(r"default\s*=\s*(\d+)", variables[start:]).group(1))
    polls_per_page = 5 * 60 // 2  # polling.mjs reads every 2 s while a task is open
    assert limit >= 10 * polls_per_page


def test_every_selectable_bedrock_model_is_invokable_by_the_agents():
    from fnmatch import fnmatch

    from compiler_optimizer.shared.bedrock_models import BEDROCK_MODELS

    variables = terraform("variables.tf")
    start = variables.index('variable "bedrock_model_patterns"')
    end = variables.index("}", variables.index("default", start))
    patterns = re.findall(r'"(arn:aws:bedrock:[^"]+)"', variables[start:end])
    for model_id in BEDROCK_MODELS:
        if re.match(r"(us|eu|apac|global)\.", model_id):
            profile = f"arn:aws:bedrock:us-east-1:761018878812:inference-profile/{model_id}"
            assert any(fnmatch(profile, p) for p in patterns), model_id
            model_id = model_id.split(".", 1)[1]
        model = f"arn:aws:bedrock:us-east-1::foundation-model/{model_id}"
        assert any(fnmatch(model, p) for p in patterns), model_id
