"""CloudWatch metrics through Embedded Metric Format log lines (action V).

With ``CLOUDWATCH_METRICS=emf`` a service writes one EMF record per forwarded series every
minute to stdout. Its log driver (awslogs on ECS, the CloudWatch agent on EC2) ships the
line, and CloudWatch Logs extracts the metrics. No agent, scraper or IAM permission is
needed, and the values come from the same collectors as the Prometheus ``/metrics`` page.

Only an allowlist of aggregate series is forwarded (see ``FORWARDED``), and only
label values from that bounded set become dimensions. Task IDs, worker IDs and model
text are never dimensions. Prometheus counters are sent as the increase since the
previous record. The first record after a restart is a zero baseline, so a restart
cannot look like a burst. Every record carries the dimension set ``[Environment(, label)]``.
Readiness and dependency records also carry ``[Environment, Service(, label)]``. Each
metric and dimension combination is billed, so that per-service set is kept to the
series that need it.
"""

import json
import logging
import threading
import time

from prometheus_client.parser import text_string_to_metric_families

# Prometheus family -> (CloudWatch metric name, forwarded label or None, unit)
FORWARDED = {
    "optimizer_service_ready": ("ServiceReady", None, "None"),
    "optimizer_dependency_up": ("DependencyUp", "dependency", "None"),
    "optimizer_oldest_active_task_seconds": ("OldestActiveTaskSeconds", None, "Seconds"),
    "optimizer_tasks": ("Tasks", "status", "Count"),
    "optimizer_fleet_workers": ("FleetWorkers", "state", "Count"),
    "optimizer_fleet_jobs": ("FleetJobs", "state", "Count"),
    "optimizer_stale_assigned_workers": ("StaleAssignedWorkers", None, "Count"),
    "optimizer_worker_heartbeat_max_age_seconds": (
        "WorkerHeartbeatMaxAgeSeconds",
        None,
        "Seconds",
    ),
    "optimizer_recovery_outbox_pending": ("RecoveryOutboxPending", None, "Count"),
    "optimizer_retries": ("Retries", "reason", "Count"),
    "optimizer_recovery_terminal": ("RecoveryTerminal", "reason", "Count"),
    "optimizer_model_calls": ("ModelCalls", None, "Count"),
    "optimizer_model_tokens": ("ModelTokens", "direction", "Count"),
}
MAX_LABEL_LENGTH = 64
SERVICE_SCOPED = frozenset({"ServiceReady", "DependencyUp"})


class EmfPublisher:
    """Turns a Prometheus text snapshot into EMF records; counters become deltas."""

    def __init__(self, *, namespace, environment, service, write=None, clock=time.time):
        self.namespace, self.environment, self.service = namespace, environment, service
        self.write = write or (lambda line: logging.getLogger("compiler_optimizer.emf").info(line))
        self.clock = clock
        self.previous = {}

    def records(self, text, extra=None):
        timestamp = int(self.clock() * 1000)
        values = []
        for family in text_string_to_metric_families(text):
            if family.name not in FORWARDED:
                continue
            name, label, unit = FORWARDED[family.name]
            for sample in family.samples:
                if family.type == "counter" and not sample.name.endswith("_total"):
                    continue  # skip *_created samples
                if family.type not in ("counter", "gauge", "unknown"):
                    continue
                key = sample.labels.get(label) if label else None
                if label and (not key or len(key) > MAX_LABEL_LENGTH):
                    continue
                value = float(sample.value)
                if family.type == "counter":
                    series = (name, key)
                    last = self.previous.get(series)
                    self.previous[series] = value
                    value = 0.0 if last is None or value < last else value - last
                values.append((name, label, key, unit, value))
        for name, value in (extra or {}).items():
            values.append((name, None, None, "None", float(value)))
        return [self._record(timestamp, *item) for item in values]

    def _record(self, timestamp, name, label, key, unit, value):
        dimensions = ["Environment", "Service"]
        record = {"Environment": self.environment, "Service": self.service, name: value}
        if label:
            dimensions.append(label)
            record[label] = key
        environment_wide = [d for d in dimensions if d != "Service"]
        # Each metric/dimension combination is billed; only readiness needs per-service series.
        sets = [dimensions, environment_wide] if name in SERVICE_SCOPED else [environment_wide]
        return {
            "_aws": {
                "Timestamp": timestamp,
                "CloudWatchMetrics": [
                    {
                        "Namespace": self.namespace,
                        "Dimensions": sets,
                        "Metrics": [{"Name": name, "Unit": unit}],
                    }
                ],
            },
            **record,
        }

    def publish(self, text, extra=None):
        records = self.records(text, extra)
        for record in records:
            self.write(json.dumps(record, sort_keys=True, separators=(",", ":")))
        return len(records)


def run_publisher(settings, metrics, stop, *, extra=None, interval=60):
    """Background loop; a failed snapshot is skipped, never fatal to the service."""
    if not settings.cloudwatch_metrics:
        return
    publisher = EmfPublisher(
        namespace=settings.metrics_namespace,
        environment=settings.metrics_environment,
        service=settings.metrics_service or settings.role,
    )
    while not stop.is_set():
        try:
            publisher.publish(metrics.render().decode(), extra() if extra else None)
        except Exception as error:  # noqa: BLE001 - monitoring must not stop the service
            logging.warning(
                json.dumps({"event": "emf_publish_failed", "error_class": type(error).__name__})
            )
        stop.wait(interval)


def start_publisher(settings, metrics, stop, *, extra=None):
    if not settings.cloudwatch_metrics:
        return None
    thread = threading.Thread(
        target=run_publisher,
        args=(settings, metrics, stop),
        kwargs={"extra": extra},
        daemon=True,
        name="emf-publisher",
    )
    thread.start()
    return thread
