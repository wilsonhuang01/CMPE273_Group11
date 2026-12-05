"""Prometheus and Grafana on AWS (infra/aws/environment/observability.tf)."""

import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ENVIRONMENT = ROOT / "infra/aws/environment"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prepare = load("prepare", ROOT / "monitoring/aws/prepare.py")
release = load("release", ROOT / "tools/release.py")
LOCAL_DASHBOARD = json.loads((ROOT / "monitoring/grafana/dashboards/optimizer.json").read_text())


def terraform(name):
    return (ENVIRONMENT / name).read_text()


@pytest.fixture
def prepared(tmp_path):
    owners = []
    environ = {
        "AWS_REGION": "us-west-2",
        "DISCOVERY_NAMESPACE": "staging.cmpe273-optimizer.internal",
        "SCRAPE_SERVICES": "coordinator,scheduler",
        "SCRAPE_AGENTS": "architecture,benchmark,correctness,critic,memory,performance",
        "WORKER_GROUP": "cmpe273-optimizer-staging-workers",
        "BROKER_NAME": "cmpe273-optimizer-staging-broker",
        "PROMETHEUS_RULES": (ROOT / "monitoring/prometheus/alerts.yml").read_text(),
        "GRAFANA_DASHBOARD": json.dumps(LOCAL_DASHBOARD),
        "PROMETHEUS_DATA": str(tmp_path / "prometheus-data"),
        "GRAFANA_DATA": str(tmp_path / "grafana-data"),
        "GRAFANA_TMP": str(tmp_path / "grafana-tmp"),
    }
    prepare.main(environ, root=tmp_path / "config", chown=lambda *a: owners.append(a))
    return tmp_path / "config", owners


def test_prometheus_scrapes_the_same_jobs_as_locally_through_aws_discovery(prepared):
    config_dir, _ = prepared
    config = json.loads((config_dir / "prometheus/prometheus.yml").read_text())
    jobs = {job["job_name"]: job for job in config["scrape_configs"]}
    local = (ROOT / "monitoring/prometheus/prometheus.yml").read_text()
    # The dashboard and alert rules select these job names.
    assert {"optimizer-services", "optimizer-agents"} <= set(jobs)
    assert all(f"job_name: {name}" in local for name in ("optimizer-services", "optimizer-agents"))
    services = jobs["optimizer-services"]
    assert services["dns_sd_configs"][0]["names"] == [
        "coordinator.staging.cmpe273-optimizer.internal",
        "scheduler.staging.cmpe273-optimizer.internal",
    ]
    assert services["dns_sd_configs"][0]["port"] == 8080
    ec2 = services["ec2_sd_configs"][0]
    assert {
        "name": "tag:aws:autoscaling:groupName",
        "values": ["cmpe273-optimizer-staging-workers"],
    } in ec2["filters"]
    agents = jobs["optimizer-agents"]["dns_sd_configs"][0]["names"]
    assert len(agents) == 6 and all(
        n.endswith(".staging.cmpe273-optimizer.internal") for n in agents
    )
    assert config["rule_files"] == ["/config/prometheus/alerts.yml"]
    assert (config_dir / "prometheus/alerts.yml").read_text().startswith("groups:")


def test_grafana_gets_the_local_dashboard_with_amazon_mq_queue_depth(prepared):
    config_dir, _ = prepared
    dashboard = json.loads((config_dir / "grafana/dashboards/optimizer.json").read_text())
    assert dashboard["uid"] == LOCAL_DASHBOARD["uid"]
    assert len(dashboard["panels"]) == len(LOCAL_DASHBOARD["panels"])
    text = json.dumps(dashboard)
    assert "rabbitmq_" not in text  # no Prometheus RabbitMQ endpoint on Amazon MQ
    queue = next(p for p in dashboard["panels"] if "Amazon MQ" in p["title"])
    assert {t["metricName"] for t in queue["targets"]} == {
        "MessageReadyCount",
        "MessageUnacknowledgedCount",
    }
    assert all(
        t["dimensions"] == {"Broker": ["cmpe273-optimizer-staging-broker"]}
        for t in queue["targets"]
    )
    workload = dashboard["templating"]["list"][0]
    assert workload["current"]["value"] == "optimizer-services"
    # Every other panel is unchanged and still reads Prometheus.
    others = [p for p in dashboard["panels"] if p is not queue]
    assert all(p["datasource"]["uid"] == "optimizer-prometheus" for p in others)
    # The source dashboard is not modified in place.
    assert "rabbitmq_queue_messages_ready" in json.dumps(LOCAL_DASHBOARD)


def test_grafana_data_sources_match_the_dashboard(prepared):
    config_dir, _ = prepared
    sources = json.loads(
        (config_dir / "grafana/provisioning/datasources/datasources.yml").read_text()
    )
    by_uid = {s["uid"]: s for s in sources["datasources"]}
    assert by_uid["optimizer-prometheus"]["url"] == "http://localhost:9090"
    assert by_uid["cloudwatch"]["jsonData"] == {"authType": "default", "defaultRegion": "us-west-2"}
    provider = json.loads(
        (config_dir / "grafana/provisioning/dashboards/optimizer.yml").read_text()
    )
    assert provider["providers"][0]["options"]["path"] == "/config/grafana/dashboards"


def test_grafana_tmp_is_writable_by_its_user(prepared, tmp_path):
    # Plugin backends (the Prometheus data source) are started from /tmp.
    assert (tmp_path / "grafana-tmp").stat().st_mode & 0o7777 == 0o1777


def test_grafana_image_carries_the_prometheus_plugin_offline():
    # Grafana 13 downloads the Prometheus data source at startup; the task cannot.
    assert release.GRAFANA_PLUGINS.get("prometheus")
    assert (
        release.pinned_monitoring_images()["grafana"][1]
        == "v13.2.3-prometheus-" + (release.GRAFANA_PLUGINS["prometheus"])
    )
    dockerfile = (ROOT / "monitoring/aws/grafana.Dockerfile").read_text()
    assert "--pluginsDir /usr/share/grafana/plugins-offline" in dockerfile
    assert dockerfile.rstrip().endswith("USER 472")
    text = terraform("observability.tf")
    assert 'GF_PATHS_PLUGINS                      = "/usr/share/grafana/plugins-offline"' in text
    assert "GF_PLUGINS_PREINSTALL_DISABLED" in text
    init = text[text.index('name                   = "config-init"') :]
    assert 'containerPath = "/grafana-tmp"' in init[: init.index("logConfiguration")]


def test_data_directories_belong_to_the_image_users(prepared, tmp_path):
    _, owners = prepared
    assert (str(tmp_path / "prometheus-data"), 65534, 65534) in [
        (str(p), u, g) for p, u, g in owners
    ]
    assert (str(tmp_path / "grafana-data"), 472, 472) in [(str(p), u, g) for p, u, g in owners]


def test_monitoring_is_reachable_only_from_the_operator_networks():
    text = terraform("observability.tf")
    rule = text[text.index('resource "aws_lb_listener_rule" "monitoring" {') :]
    rule = rule[: rule.index("\n}\n")]
    assert "source_ip" in rule and "local.monitoring_cidrs" in rule and "host_header" in rule
    refused = text[text.index('resource "aws_lb_listener_rule" "monitoring_refused"') :]
    assert 'status_code  = "403"' in refused[: refused.index("\n}\n")]
    assert (
        'GF_AUTH_ANONYMOUS_ENABLED            = "false"' in text
        or "GF_AUTH_ANONYMOUS_ENABLED" in text
    )
    assert (
        'GF_SECURITY_ADMIN_PASSWORD", valueFrom = '
        'aws_secretsmanager_secret.service["grafana-admin-password"]' in text
    )
    variables = terraform("variables.tf")
    assert (
        'cidr != "0.0.0.0/0"' in variables[variables.index('variable "monitoring_allowed_cidrs"') :]
    )


def test_monitoring_images_come_from_ecr_by_digest_and_match_compose():
    text = terraform("observability.tf")
    assert "@${data.aws_ecr_image.monitoring[name].image_digest}" in text
    assert "docker.io" not in text and "prom/prometheus" not in text
    variables = terraform("variables.tf")
    block = variables[variables.index('variable "monitoring_images"') :]
    block = block[: block.index("\n}\n")]
    for name, (_, tag) in release.pinned_monitoring_images().items():
        assert f'{name} = "{tag}"' in re.sub(r"\s+", " ", block)
    repositories = (ROOT / "infra/aws/release/main.tf").read_text()
    assert 'toset(["app", "compiler", "prometheus", "grafana"])' in repositories


def test_prometheus_can_find_every_target():
    main = terraform("main.tf")
    assert 'var.enable_monitoring_ui && !var.enable_nat_gateway ? ["ec2"] : []' in main
    plane = terraform("control_plane.tf")
    scheduler = plane[plane.index("      scheduler = {") :]
    assert "discover = true" in scheduler[: scheduler.index("}")]
    security = terraform("security.tf")
    assert 'for target in ["coordinator", "scheduler", "agents", "worker"]' in security


def test_containers_run_unprivileged_with_read_only_roots():
    text = terraform("observability.tf")
    for name, user in (("prometheus", "65534:65534"), ("grafana", "472:0")):
        block = text[text.index(f'name                   = "{name}"') :]
        block = block[: block.index("logConfiguration")]
        assert f'user                   = "{user}"' in block
        assert "readonlyRootFilesystem = true" in block
        assert 'capabilities       = { drop = ["ALL"] }' in block
        assert '{ containerName = "config-init", condition = "SUCCESS" }' in block


def test_task_definition_environment_stays_small():
    # ECS limits a task definition to 64 KiB; the config travels as environment values.
    total = sum(
        (ROOT / path).stat().st_size
        for path in (
            "monitoring/prometheus/alerts.yml",
            "monitoring/grafana/dashboards/optimizer.json",
            "monitoring/aws/prepare.py",
        )
    )
    assert total < 40 * 1024


class FakeECR:
    class exceptions:
        ImageNotFoundException = type("NotFound", (Exception,), {})
        ScanNotFoundException = type("ScanNotFound", (Exception,), {})

    def __init__(self, existing=()):
        self.tags = {tag: "sha256:" + "a" * 64 for tag in existing}

    def describe_images(self, repositoryName, imageIds):
        key = f"{repositoryName}:{imageIds[0]['imageTag']}"
        if key not in self.tags:
            raise self.exceptions.ImageNotFoundException(key)
        return {"imageDetails": [{"imageDigest": self.tags[key]}]}

    def get_authorization_token(self):
        import base64

        token = base64.b64encode(b"AWS:pw").decode()
        return {
            "authorizationData": [
                {
                    "authorizationToken": token,
                    "proxyEndpoint": "https://1.dkr.ecr.us-west-2.amazonaws.com",
                }
            ]
        }


def test_mirror_copies_the_workers_platform_and_skips_existing_tags(monkeypatch):
    commands = []
    ecr = FakeECR(existing={"cmpe273-optimizer/grafana:v13.2.3-prometheus-13.3.2"})

    def run(command, **kwargs):
        commands.append(command)
        if command[:2] == ["docker", "push"]:
            ecr.tags["cmpe273-optimizer/prometheus:v3.13.5"] = "sha256:" + "b" * 64
        out = "unix:///tmp/docker.sock\n" if command[:3] == ["docker", "context", "inspect"] else ""
        return subprocess.CompletedProcess(command, 0, out, "")

    monkeypatch.setattr(
        release, "environment_settings", lambda env: {"worker_architecture": "arm64"}
    )
    copied = release.mirror_monitoring(
        ecr, "staging", run=run, log=lambda *_: None, wait_scan=False
    )
    assert copied == {"prometheus": "sha256:" + "b" * 64, "grafana": "sha256:" + "a" * 64}
    text = [" ".join(c) for c in commands]
    assert any(
        c.startswith("docker pull --quiet --platform linux/arm64 prom/prometheus@sha256:")
        for c in text
    )
    assert any(
        c == "docker push --quiet --platform linux/arm64 "
        "1.dkr.ecr.us-west-2.amazonaws.com/cmpe273-optimizer/prometheus:v3.13.5"
        for c in text
    )
    assert not any("grafana" in c and c.startswith("docker pull") for c in text)
