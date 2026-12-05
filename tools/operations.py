"""Operating a deployed environment (action V): `./project ops <command> --env <name>`.

Every command reads the environment's published configuration
(/cmpe273-optimizer/<env>/environment) instead of Terraform state, so it needs only the
operator's AWS credentials, never service credentials. The client API token is the one
exception: `preserve-evidence` and `smoke` read it from Secrets Manager in memory to call
the endpoint as a client would.

  status             ECS services, worker hosts and alarms that are firing
  trace              one task from submission to final decision and worker evidence
  snapshot           manual database snapshot plus a restore-point record
  restore-check      restore the database to a point in time as a separate instance and
                     verify it against the artifact bucket from inside the VPC
  replace-worker     drain and replace one worker host
  refresh-workers    replace every worker host (for example after `infra rotate --secret tls`)
  preserve-evidence  download task results and copy them to the account evidence bucket
                     before an environment is torn down
  smoke              authenticated submit/wait/download through the public endpoint
  alarm-test         force one alarm into ALARM to prove notifications arrive
  web-capability     run `smoke`, then publish the observed native capability that enables
                     submissions in the web frontend (--withdraw disables them again)
"""

import argparse
import datetime
import json
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "infra" / "aws" / "config"
OPS = ROOT / "var" / "ops"
PROJECT = "cmpe273-optimizer"
ENVIRONMENTS = ("dev", "staging", "production")
TASK_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
SMOKE_PACKAGE = ROOT / "examples" / "sum-array"


class OpsError(Exception):
    pass


def now():
    return datetime.datetime.now(datetime.UTC).replace(microsecond=0)


def stamp(moment=None):
    return (moment or now()).strftime("%Y%m%d%H%M%S")


# --- Environment context ------------------------------------------------------------


class Environment:
    """AWS clients plus the environment's published, non-secret configuration."""

    def __init__(self, name, session=None, config=None):
        if name not in ENVIRONMENTS:
            raise OpsError(f"unknown environment {name!r}")
        self.name = name
        if session is None:
            try:
                import boto3
            except ImportError as error:
                raise OpsError("boto3 is required: pip install -e '.[aws]'") from error
            region = json.loads((CONFIG / f"{name}.tfvars.json").read_text())["region"]
            session = boto3.session.Session(region_name=region)
        self.session = session
        self._clients = {}
        self.config = config or self._load()

    def client(self, name):
        if name not in self._clients:
            self._clients[name] = self.session.client(name)
        return self._clients[name]

    def _load(self):
        ssm = self.client("ssm")
        try:
            value = ssm.get_parameter(Name=f"/{PROJECT}/{self.name}/environment")
        except ssm.exceptions.ParameterNotFound as error:
            raise OpsError(f"{self.name} has no infrastructure; run ./project infra up") from error
        config = json.loads(value["Parameter"]["Value"])
        if config.get("schema_version", 0) < 3:
            raise OpsError(f"{self.name} infrastructure predates actions T-V; re-apply it")
        return config

    @property
    def prefix(self):
        return f"{PROJECT}-{self.name}"

    def release(self):
        ssm = self.client("ssm")
        try:
            value = ssm.get_parameter(Name=f"/{PROJECT}/{self.name}/release")
        except ssm.exceptions.ParameterNotFound:
            return None
        return json.loads(value["Parameter"]["Value"])

    def api_token(self):
        secret = f"{PROJECT}/{self.name}/optimizer-api-token"
        return self.client("secretsmanager").get_secret_value(SecretId=secret)["SecretString"]


def write_record(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, default=str) + "\n")
    return path


# --- status -------------------------------------------------------------------------------


def status(env):
    plane, workers = env.config["control_plane"], env.config["workers"]
    services = env.client("ecs").describe_services(
        cluster=plane["cluster"], services=plane["services"]
    )["services"]
    group = env.client("autoscaling").describe_auto_scaling_groups(
        AutoScalingGroupNames=[workers["auto_scaling_group"]]
    )["AutoScalingGroups"]
    alarms = env.client("cloudwatch").describe_alarms(
        AlarmNamePrefix=env.prefix + "-", StateValue="ALARM"
    )["MetricAlarms"]
    return {
        "environment": env.name,
        "release": (env.release() or {}).get("version"),
        "services": {
            s["serviceName"]: f"{s['runningCount']}/{s['desiredCount']}" for s in services
        },
        "workers": [
            {
                "instance": i["InstanceId"],
                "state": i["LifecycleState"],
                "health": i["HealthStatus"],
                "type": i.get("InstanceType"),
                "zone": i["AvailabilityZone"],
            }
            for i in (group[0]["Instances"] if group else [])
        ],
        "alarms": sorted(a["AlarmName"] for a in alarms),
        "web": (env.config.get("web") or {}).get("url") or None,
    }


# --- trace ----------------------------------------------------------------------------------


def insights(logs, groups, query, start, end, *, timeout=120, poll=2, sleep=time.sleep):
    query_id = logs.start_query(
        logGroupNames=groups,
        startTime=int(start.timestamp()),
        endTime=int(end.timestamp()),
        queryString=query,
        limit=10000,
    )["queryId"]
    deadline = time.monotonic() + timeout
    while True:
        response = logs.get_query_results(queryId=query_id)
        if response["status"] == "Complete":
            return [{f["field"]: f["value"] for f in row} for row in response["results"]]
        if response["status"] in ("Failed", "Cancelled", "Timeout"):
            raise OpsError(f"Logs Insights query {response['status']}")
        if time.monotonic() > deadline:
            raise OpsError("Logs Insights query did not finish")
        sleep(poll)


FINAL_EVENTS = ("task_completed", "recovery_terminal")


def event_name(row):
    try:
        return json.loads(row.get("@message", "{}")).get("event")
    except (ValueError, AttributeError):
        return None


def trace(env, task_id, hours=24, *, sleep=time.sleep):
    """Every structured event for a task, then the jobs and workers it used and their
    events, in time order. Identifiers are validated, so they cannot alter the query."""
    if not TASK_ID.match(task_id):
        raise OpsError("task ID must be a UUID")
    logs = env.client("logs")
    end = now()
    start = end - datetime.timedelta(hours=hours)
    services = list(env.config["control_plane"]["log_groups"].values())
    fields = "fields @timestamp, @logStream, @message"
    first = insights(
        logs,
        services,
        f'{fields} | filter @message like "{task_id}" | sort @timestamp asc',
        start,
        end,
        sleep=sleep,
    )
    related = set()
    for row in first:
        try:
            event = json.loads(row.get("@message", "{}"))
        except ValueError:
            continue
        for key in ("job_id", "worker_id"):
            value = event.get(key)
            if isinstance(value, str) and re.fullmatch(r"[0-9a-f-]{8,64}", value):
                related.add(value)
    second = []
    if related:
        pattern = "|".join(sorted(related))
        groups = [*services, env.config["workers"]["log_group"]]
        second = insights(
            logs,
            groups,
            f"{fields} | filter @message like /{pattern}/ | sort @timestamp asc",
            start,
            end,
            sleep=sleep,
        )
    seen, timeline = set(), []
    for row in sorted(first + second, key=lambda r: r.get("@timestamp", "")):
        key = (row.get("@timestamp"), row.get("@logStream"), row.get("@message"))
        if key not in seen:
            seen.add(key)
            timeline.append(row)
    decisions = [r for r in timeline if event_name(r) in FINAL_EVENTS]
    return {
        "task_id": task_id,
        "events": timeline,
        "related_ids": sorted(related),
        "final_decision_events": len(decisions),
    }


# --- snapshot and restore -----------------------------------------------------------------


def snapshot(env, *, wait=True, sleep=time.sleep):
    rds = env.client("rds")
    database = env.config["operations"]["database_identifier"]
    identifier = f"{database}-manual-{stamp()}"
    rds.create_db_snapshot(
        DBSnapshotIdentifier=identifier,
        DBInstanceIdentifier=database,
        Tags=[{"Key": "Purpose", "Value": "operator-restore-point"}],
    )
    if wait:
        rds.get_waiter("db_snapshot_available").wait(
            DBSnapshotIdentifier=identifier, WaiterConfig={"Delay": 30, "MaxAttempts": 120}
        )
    bucket = env.config["data_services"]["artifacts"]["bucket"]
    versioning = env.client("s3").get_bucket_versioning(Bucket=bucket).get("Status")
    record = {
        "environment": env.name,
        "created_at": now().isoformat(),
        "database_snapshot": identifier,
        "artifact_bucket": bucket,
        "artifact_versioning": versioning,
        "release": env.release(),
        "note": "Artifacts are content-addressed and never overwritten; the live bucket "
        "plus this snapshot is a consistent set while referenced objects exist.",
    }
    write_record(OPS / env.name / f"restore-point-{identifier}.json", record)
    return record


def restore_request(env, identifier, *, to_time=None, snapshot_id=None):
    ops = env.config["operations"]
    common = {
        "DBInstanceIdentifier": identifier,
        "DBSubnetGroupName": ops["database_subnets"],
        "VpcSecurityGroupIds": [ops["data_security_group"]],
        "DBParameterGroupName": ops["database_parameters"],
        "MultiAZ": False,
        "PubliclyAccessible": False,
        "DeletionProtection": False,
        "CopyTagsToSnapshot": True,
        "Tags": [{"Key": "Purpose", "Value": "restore-check"}],
    }
    if snapshot_id:
        return "restore_db_instance_from_db_snapshot", {
            **common,
            "DBSnapshotIdentifier": snapshot_id,
        }
    request = {
        **common,
        "SourceDBInstanceIdentifier": ops["database_identifier"],
        "ManageMasterUserPassword": True,
        "MasterUserSecretKmsKeyId": ops["secrets_kms_key"],
    }
    if to_time:
        request["RestoreTime"] = datetime.datetime.fromisoformat(to_time)
    else:
        request["UseLatestRestorableTime"] = True
    return "restore_db_instance_to_point_in_time", request


def restore_check(env, *, to_time=None, snapshot_id=None, keep=False, limit=None):
    """Restore into <db>-restore-<ts>, check it from inside the VPC, then delete it."""
    rds = env.client("rds")
    identifier = f"{env.config['operations']['database_identifier']}-restore-{stamp()}"
    method, request = restore_request(env, identifier, to_time=to_time, snapshot_id=snapshot_id)
    started = time.monotonic()
    getattr(rds, method)(**request)
    try:
        rds.get_waiter("db_instance_available").wait(
            DBInstanceIdentifier=identifier, WaiterConfig={"Delay": 30, "MaxAttempts": 120}
        )
        instance = rds.describe_db_instances(DBInstanceIdentifier=identifier)["DBInstances"][0]
        if snapshot_id and not instance.get("MasterUserSecret"):
            rds.modify_db_instance(
                DBInstanceIdentifier=identifier,
                ManageMasterUserPassword=True,
                MasterUserSecretKmsKeyId=env.config["operations"]["secrets_kms_key"],
                ApplyImmediately=True,
            )
            rds.get_waiter("db_instance_available").wait(DBInstanceIdentifier=identifier)
            instance = rds.describe_db_instances(DBInstanceIdentifier=identifier)["DBInstances"][0]
        restored_seconds = round(time.monotonic() - started)
        payload = {
            "mode": "consistency",
            "database_host": instance["Endpoint"]["Address"],
            "database_secret_id": instance["MasterUserSecret"]["SecretArn"],
            "limit": limit,
        }
        response = env.client("lambda").invoke(
            FunctionName=f"{env.prefix}-service-check", Payload=json.dumps(payload).encode()
        )
        report = json.loads(response["Payload"].read())
        if response.get("FunctionError"):
            raise OpsError(f"consistency check failed to run: {report}")
    finally:
        if not keep:
            rds.delete_db_instance(
                DBInstanceIdentifier=identifier,
                SkipFinalSnapshot=True,
                DeleteAutomatedBackups=True,
            )
    record = {
        "environment": env.name,
        "restored_instance": identifier,
        "source": snapshot_id or f"point in time {to_time or 'latest restorable'}",
        "restore_seconds": restored_seconds,
        "report": report,
        "kept": keep,
    }
    write_record(OPS / env.name / f"restore-check-{identifier}.json", record)
    if not report.get("ok"):
        raise OpsError(f"restored database is not consistent: {json.dumps(report)}")
    return record


# --- workers ----------------------------------------------------------------------------------


def group(env):
    name = env.config["workers"]["auto_scaling_group"]
    groups = env.client("autoscaling").describe_auto_scaling_groups(AutoScalingGroupNames=[name])[
        "AutoScalingGroups"
    ]
    if not groups:
        raise OpsError(f"no Auto Scaling group {name}")
    return groups[0]


def in_service(described):
    return [i for i in described["Instances"] if i["LifecycleState"] == "InService"]


def replace_worker(env, instance_id, *, timeout=3600, poll=20, sleep=time.sleep):
    """The drain hook lets the host finish its lease before it terminates."""
    current = group(env)
    if instance_id not in {i["InstanceId"] for i in current["Instances"]}:
        raise OpsError(f"{instance_id} is not in {current['AutoScalingGroupName']}")
    env.client("autoscaling").terminate_instance_in_auto_scaling_group(
        InstanceId=instance_id, ShouldDecrementDesiredCapacity=False
    )
    started = time.monotonic()
    deadline = started + timeout
    while time.monotonic() < deadline:
        sleep(poll)
        described = group(env)
        healthy = [i for i in in_service(described) if i["InstanceId"] != instance_id]
        gone = instance_id not in {i["InstanceId"] for i in described["Instances"]}
        if gone and len(healthy) >= described["DesiredCapacity"]:
            return {
                "replaced": instance_id,
                "in_service": [i["InstanceId"] for i in healthy],
                "seconds": round(time.monotonic() - started),
            }
    raise OpsError(f"{instance_id} was not replaced within {timeout}s")


def refresh_workers(env, *, wait=True):
    sys.path.insert(0, str(ROOT / "tools"))
    import release

    return release.refresh_workers(
        env.client("autoscaling"), env.config["workers"]["auto_scaling_group"], wait=wait
    )


# --- client access -----------------------------------------------------------------------------


# The coordinator refuses uploads whose remaining deadline exceeds MAX_TRANSFER_SECONDS
# (120 s); a client deadline of exactly 120 s can arrive slightly above that after gRPC
# rounds it, so operator calls keep a margin. Long waits poll within their own limit.
OPERATOR_RPC_SECONDS = 110


def api_client(env, timeout=OPERATOR_RPC_SECONDS):
    from compiler_optimizer.client import OptimizerClient, client_channel

    endpoint = env.config["control_plane"]["api_endpoint"]
    if not endpoint:
        raise OpsError(
            f"{env.name} has no client endpoint; set api_allowed_cidrs, api_domain_name and "
            "a hosted zone or certificate in the local tfvars and re-apply"
        )
    token = env.api_token()
    channel = client_channel(endpoint, tls=True, token=token)
    return channel, OptimizerClient(channel, token=token, timeout=timeout)


def preserve_evidence(env, task_ids, output, *, upload=True):
    """Results through the public API, plus the release and configuration they ran on."""
    output = Path(output)
    channel, client = api_client(env)
    saved = []
    try:
        for task_id in task_ids:
            if not TASK_ID.match(task_id):
                raise OpsError(f"{task_id!r} is not a task ID")
            destination = output / task_id
            client.download(task_id, destination)
            saved.append(task_id)
    finally:
        channel.close()
    write_record(
        output / "context.json",
        {
            "environment": env.name,
            "preserved_at": now().isoformat(),
            "release": env.release(),
            "tasks": saved,
            "configuration": {
                k: env.config[k] for k in ("capacity", "retention", "control_plane", "workers")
            },
        },
    )
    uploaded = []
    if upload:
        bucket = env.config["workers"]["evidence_bucket"]
        s3 = env.client("s3")
        base = f"{env.name}/preserved/{stamp()}"
        for path in sorted(p for p in output.rglob("*") if p.is_file()):
            key = f"{base}/{path.relative_to(output).as_posix()}"
            s3.upload_file(str(path), bucket, key)
            uploaded.append(key)
    return {"tasks": saved, "directory": str(output), "uploaded": len(uploaded)}


def smoke(env, *, package=SMOKE_PACKAGE, wait_seconds=900):
    """The completion check for T from a Mac: authenticated submit, wait and download, and
    an unauthenticated call refused before any task data is read."""
    import grpc

    from compiler_optimizer.client import client_channel, prepare_upload
    from compiler_optimizer.runtime.grpc_health import check_health
    from compiler_optimizer.shared.v1 import contracts_pb2 as pb
    from compiler_optimizer.shared.v1 import contracts_pb2_grpc as rpc
    from compiler_optimizer.workers.package import read_package

    endpoint = env.config["control_plane"]["api_endpoint"]
    channel, client = api_client(env)
    result = {"endpoint": endpoint}
    try:
        result["health"] = "SERVING" if check_health(channel) else "NOT_SERVING"
        anonymous = client_channel(endpoint, tls=True, token="x" * 32)
        try:
            rpc.CoordinatorServiceStub(anonymous).GetOptimizationResult(
                pb.OptimizationQuery(task_id="00000000-0000-4000-8000-000000000000"),
                timeout=15,
            )
            result["unauthenticated"] = "ACCEPTED"
        except grpc.RpcError as error:
            result["unauthenticated"] = error.code().name
        finally:
            anonymous.close()
        with tempfile.TemporaryDirectory() as scratch:
            built = read_package(package)
            header = prepare_upload(built, Path(scratch) / "request.json")
            started = time.monotonic()
            client.submit(header, built.package_bundle)
            task_id = header.meta.task_id
            final = client.wait(task_id, seconds=wait_seconds)
            result.update(
                task_id=task_id, status=final.status, seconds=round(time.monotonic() - started, 1)
            )
            client.download(task_id, Path(scratch) / "result")
            result["downloaded"] = sorted(p.name for p in (Path(scratch) / "result").iterdir())
    finally:
        channel.close()
    if result.get("unauthenticated") != "UNAUTHENTICATED":
        raise OpsError(f"unauthenticated request was not refused: {result}")
    return result


# --- web frontend capability ------------------------------------------------------------------

WEB_CAPABILITY_PENDING = "pending: run ./project ops web-capability"


def web_settings(env):
    web = env.config.get("web") or {}
    if not web.get("capability_parameter"):
        raise OpsError(
            f"{env.name} has no web frontend; set web_domain_name and web_hosted_zone_id in "
            "the local tfvars and re-apply"
        )
    return web


def web_capability_record(env, smoke_result, release, checked_at=None):
    """The adapter's capability record, built only from what an end-to-end task proved.

    The web adapter enables submissions only when the record names its own coordinator
    endpoint with TLS, readiness with execution enabled, and native C17 execution on the
    environment's worker target (compiler_optimizer.web.adapter.Adapter.capability).
    """
    if smoke_result.get("health") != "SERVING":
        raise OpsError(f"coordinator is not SERVING: {smoke_result.get('health')}")
    if smoke_result.get("status") != "completed":
        raise OpsError(f"smoke task did not complete: {smoke_result.get('status')}")
    if not release:
        raise OpsError(f"nothing is deployed to {env.name}")
    checked = (checked_at or now()).isoformat()
    target = env.config["workers"]["target"]
    return {
        "schema_version": 1,
        "kind": "observed_cloud_backend",
        "environment": env.name,
        "scope": f"AWS {env.name}: one authenticated end-to-end task through the client API",
        "release": release["version"],
        "source_revision": release["source_revision"],
        "configuration": {
            "coordinator_endpoint": env.config["control_plane"]["coordinator_rpc"],
            "tls": True,
            "execution_backend": "remote",
        },
        "readiness": {
            "checked_at": checked,
            "response": {
                "service": "coordinator",
                "infrastructure_ready": True,
                "execution_enabled": True,
            },
        },
        "native_capability": {
            "checked_at": checked,
            "target": target,
            "native_execution": True,
            "compiler": {
                "language": "c17",
                "target": target,
                "image_digest": release["images"]["compiler"].rsplit("@", 1)[-1],
            },
        },
        "smoke": {k: smoke_result.get(k) for k in ("task_id", "status", "seconds")},
    }


def publish_web_capability(env, *, withdraw=False, run_smoke=smoke):
    """Store the record (or the placeholder) and restart the web task so it reads it."""
    web = web_settings(env)
    if withdraw:
        value, record = WEB_CAPABILITY_PENDING, None
    else:
        record = web_capability_record(env, run_smoke(env), env.release())
        value = json.dumps(record, separators=(",", ":"), sort_keys=True)
        if len(value) > 4096:
            raise OpsError("capability record exceeds the SSM standard parameter size")
        write_record(OPS / env.name / f"web-capability-{stamp()}.json", record)
    env.client("ssm").put_parameter(
        Name=web["capability_parameter"], Value=value, Type="String", Overwrite=True
    )
    env.client("ecs").update_service(
        cluster=env.config["control_plane"]["cluster"],
        service="web",
        forceNewDeployment=True,
    )
    return {
        "parameter": web["capability_parameter"],
        "submissions": "disabled" if withdraw else "enabled",
        "url": web["url"],
        "record": record,
    }


# --- alarms ------------------------------------------------------------------------------------


def alarm_test(env, alarm=None):
    cloudwatch = env.client("cloudwatch")
    name = alarm or f"{env.prefix}-queue-age"
    cloudwatch.set_alarm_state(
        AlarmName=name,
        StateValue="ALARM",
        StateReason="Operator notification test (./project ops alarm-test); "
        "CloudWatch restores the real state at the next evaluation.",
    )
    return {"alarm": name, "topic": env.config["monitoring"]["alarm_topic"]}


# --- command line --------------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="./project ops",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "command",
        choices=(
            "status",
            "trace",
            "snapshot",
            "restore-check",
            "replace-worker",
            "refresh-workers",
            "preserve-evidence",
            "smoke",
            "alarm-test",
            "web-capability",
        ),
    )
    parser.add_argument("--env", choices=ENVIRONMENTS, default="staging")
    parser.add_argument("--task-id", action="append", default=[])
    parser.add_argument("--hours", type=int, default=24, help="trace: how far back to search")
    parser.add_argument("--to-time", help="restore-check: ISO-8601 point in time (UTC)")
    parser.add_argument("--snapshot", help="restore-check: restore this snapshot instead")
    parser.add_argument("--keep", action="store_true", help="restore-check: keep the instance")
    parser.add_argument("--instance-id", help="replace-worker: the host to replace")
    parser.add_argument("--output", help="preserve-evidence: local directory")
    parser.add_argument("--no-upload", action="store_true")
    parser.add_argument("--alarm", help="alarm-test: alarm name (default <env>-queue-age)")
    parser.add_argument(
        "--withdraw", action="store_true", help="web-capability: disable web submissions"
    )
    args = parser.parse_args(argv)
    try:
        env = Environment(args.env)
        if args.command == "status":
            result = status(env)
        elif args.command == "trace":
            if len(args.task_id) != 1:
                raise OpsError("trace needs exactly one --task-id")
            result = trace(env, args.task_id[0], args.hours)
        elif args.command == "snapshot":
            result = snapshot(env)
        elif args.command == "restore-check":
            result = restore_check(
                env, to_time=args.to_time, snapshot_id=args.snapshot, keep=args.keep
            )
        elif args.command == "replace-worker":
            if not args.instance_id:
                raise OpsError("replace-worker needs --instance-id (see ./project ops status)")
            result = replace_worker(env, args.instance_id)
        elif args.command == "refresh-workers":
            result = {"workers": refresh_workers(env)}
        elif args.command == "preserve-evidence":
            if not args.task_id:
                raise OpsError("preserve-evidence needs at least one --task-id")
            output = args.output or OPS / env.name / f"evidence-{stamp()}"
            result = preserve_evidence(env, args.task_id, output, upload=not args.no_upload)
        elif args.command == "smoke":
            result = smoke(env)
        elif args.command == "web-capability":
            result = publish_web_capability(env, withdraw=args.withdraw)
        else:
            result = alarm_test(env, args.alarm)
    except OpsError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
