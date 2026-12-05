"""Prepare Prometheus and Grafana configuration for the AWS monitoring task.

The ECS task runs this once, as root, in the app image before Prometheus and Grafana start
(the `config-init` container in infra/aws/environment/observability.tf). It writes the same
alert rules and dashboard that the local Compose stack uses, with AWS service discovery in
place of Compose host names, and hands the data directories to the non-root users of the
two upstream images. Inputs arrive as environment variables; JSON is valid YAML, so the
generated configuration files are written as JSON.
"""

import copy
import json
import os
from pathlib import Path

PROMETHEUS_UID = 65534  # "nobody" in the prom/prometheus image
GRAFANA_UID = 472  # "grafana" in the grafana/grafana image
METRICS_PORT = 8080
CLOUDWATCH_UID = "cloudwatch"
PROMETHEUS_DATASOURCE_UID = "optimizer-prometheus"  # the uid the local dashboard expects
# Amazon MQ does not expose RabbitMQ's Prometheus plugin; its broker metrics are in CloudWatch.
QUEUE_METRICS = {
    "rabbitmq_queue_messages_ready": ("MessageReadyCount", "ready"),
    "rabbitmq_queue_messages_unacked": ("MessageUnacknowledgedCount", "unacknowledged"),
}


def prometheus_config(namespace, services, agents, worker_group, region):
    """Scrape the same jobs as monitoring/prometheus/prometheus.yml, found through AWS."""
    relabel = [
        {
            "source_labels": ["__meta_dns_name"],
            "regex": r"([^.]+)\..*",
            "target_label": "service",
        }
    ]
    return {
        "global": {"scrape_interval": "15s", "evaluation_interval": "15s"},
        "rule_files": ["/config/prometheus/alerts.yml"],
        "scrape_configs": [
            {
                "job_name": "optimizer-services",
                "dns_sd_configs": [
                    {
                        "names": [f"{name}.{namespace}" for name in services],
                        "type": "A",
                        "port": METRICS_PORT,
                    }
                ],
                # The EC2 workers run outside ECS: find the Auto Scaling group's instances.
                "ec2_sd_configs": [
                    {
                        "region": region,
                        "port": METRICS_PORT,
                        "filters": [
                            {"name": "tag:aws:autoscaling:groupName", "values": [worker_group]},
                            {"name": "instance-state-name", "values": ["running"]},
                        ],
                    }
                ],
                "relabel_configs": [
                    *relabel,
                    {
                        "source_labels": ["__meta_ec2_instance_id"],
                        "regex": "(.+)",
                        "target_label": "service",
                        "replacement": "worker",
                    },
                    {
                        "source_labels": ["__meta_ec2_instance_id"],
                        "regex": "(.+)",
                        "target_label": "instance",
                    },
                ],
            },
            {
                "job_name": "optimizer-agents",
                "dns_sd_configs": [
                    {
                        "names": [f"{name}.{namespace}" for name in agents],
                        "type": "A",
                        "port": METRICS_PORT,
                    }
                ],
                "relabel_configs": relabel,
            },
            {"job_name": "prometheus", "static_configs": [{"targets": ["localhost:9090"]}]},
        ],
    }


def datasources(region):
    return {
        "apiVersion": 1,
        "datasources": [
            {
                "name": "Prometheus",
                "uid": PROMETHEUS_DATASOURCE_UID,
                "type": "prometheus",
                "access": "proxy",
                "url": "http://localhost:9090",
                "isDefault": True,
                "editable": False,
            },
            {
                # The task role grants read-only CloudWatch metrics and log queries.
                "name": "CloudWatch",
                "uid": CLOUDWATCH_UID,
                "type": "cloudwatch",
                "editable": False,
                "jsonData": {"authType": "default", "defaultRegion": region},
            },
        ],
    }


def dashboard_provider():
    return {
        "apiVersion": 1,
        "providers": [
            {
                "name": "optimizer",
                "orgId": 1,
                "folder": "Compiler Optimizer",
                "type": "file",
                "disableDeletion": True,
                "editable": False,
                "options": {"path": "/config/grafana/dashboards"},
            }
        ],
    }


def aws_dashboard(source, broker, region):
    """The local dashboard, with RabbitMQ panels read from Amazon MQ in CloudWatch and the
    evidence-store choice limited to the AWS services (there is no host job on AWS)."""
    dashboard = copy.deepcopy(source)
    for panel in dashboard.get("panels", []):
        targets = panel.get("targets", [])
        queue = [t for t in targets if t.get("expr") in QUEUE_METRICS]
        if not queue:
            continue
        panel["title"] = f"{panel.get('title', 'Queue')} (Amazon MQ)"
        panel["datasource"] = {"type": "cloudwatch", "uid": CLOUDWATCH_UID}
        panel["targets"] = [
            {
                "refId": target.get("refId", chr(ord("A") + index)),
                "datasource": {"type": "cloudwatch", "uid": CLOUDWATCH_UID},
                "queryMode": "Metrics",
                "region": region,
                "namespace": "AWS/AmazonMQ",
                "metricName": QUEUE_METRICS[target["expr"]][0],
                "dimensions": {"Broker": [broker]},
                "statistic": "Maximum",
                "period": "60",
                "matchExact": True,
                "label": QUEUE_METRICS[target["expr"]][1],
                "metricQueryType": 0,
                "metricEditorMode": 0,
            }
            for index, target in enumerate(queue)
        ]
    for variable in dashboard.get("templating", {}).get("list", []):
        if variable.get("name") == "workload":
            option = {"text": "optimizer-services", "value": "optimizer-services"}
            variable["query"] = "optimizer-services"
            variable["current"] = option
            variable["options"] = [{**option, "selected": True}]
    return dashboard


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


def main(environ=os.environ, root=Path("/config"), chown=os.chown):
    region = environ["AWS_REGION"]
    services = environ["SCRAPE_SERVICES"].split(",")
    agents = environ["SCRAPE_AGENTS"].split(",")
    config = prometheus_config(
        environ["DISCOVERY_NAMESPACE"], services, agents, environ["WORKER_GROUP"], region
    )
    write(root / "prometheus/prometheus.yml", json.dumps(config, indent=1))
    write(root / "prometheus/alerts.yml", environ["PROMETHEUS_RULES"])
    provisioning = root / "grafana/provisioning"
    write(provisioning / "datasources/datasources.yml", json.dumps(datasources(region), indent=1))
    write(provisioning / "dashboards/optimizer.yml", json.dumps(dashboard_provider(), indent=1))
    (provisioning / "plugins").mkdir(parents=True, exist_ok=True)
    (provisioning / "alerting").mkdir(parents=True, exist_ok=True)
    dashboard = aws_dashboard(
        json.loads(environ["GRAFANA_DASHBOARD"]), environ["BROKER_NAME"], region
    )
    write(root / "grafana/dashboards/optimizer.json", json.dumps(dashboard, indent=1))
    for directory, uid in (
        (Path(environ.get("PROMETHEUS_DATA", "/prometheus")), PROMETHEUS_UID),
        (Path(environ.get("GRAFANA_DATA", "/var/lib/grafana")), GRAFANA_UID),
    ):
        directory.mkdir(parents=True, exist_ok=True)
        chown(directory, uid, uid)
        directory.chmod(0o750)
    # Grafana starts plugin backends from /tmp; Fargate creates the volume owned by root.
    scratch = Path(environ.get("GRAFANA_TMP", "/grafana-tmp"))
    scratch.mkdir(parents=True, exist_ok=True)
    scratch.chmod(0o1777)
    print(json.dumps({"event": "monitoring_config_ready", "targets": services + agents}))


if __name__ == "__main__":
    main()
