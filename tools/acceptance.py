"""Cloud acceptance in a disposable environment (action W): `./project acceptance`.

Each scenario submits real work through the authenticated endpoint, injects one fault
through the AWS APIs while that work is in flight, then measures, rather than infers:

- recovery time: from the fault until the affected component is back to its desired
  state (service tasks, hosts, broker, cache or database available);
- completion: every submitted task reaches a terminal state before its deadline;
- one immutable final decision: each task's result is read twice, minutes apart, and
  must be byte-identical. The coordinator logs must show at most one task_completed
  event per task;
- no acceptance-gate bypass: a candidate is never both selected and rejected in a report.

The results are compared with the targets declared in
infra/aws/config/acceptance-targets.json. Evidence goes to var/acceptance/<env>/<run>/ and
to the account evidence bucket under <env>/acceptance/<run>/. Recorded with it: the
release digests, the worker hosts' instance identity and placement, and the time window
for the cost query (`cost`, which Cost Explorer can answer about a day later).

Scenarios: baseline, coordinator-loss, worker-crash, worker-drain, broker-interruption,
cache-loss, database-failover, duplicate-delivery, scaling, concurrency, restore,
evaluate (single- versus multi-agent evaluation on a drained worker host), all.
Run it only against staging or dev: it really stops tasks, reboots services and
terminates hosts.
"""

import argparse
import concurrent.futures
import datetime
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import operations  # noqa: E402
from operations import Environment, OpsError, now, stamp, write_record  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ROOT / "infra" / "aws" / "config" / "acceptance-targets.json"
RUNS = ROOT / "var" / "acceptance"
TERMINAL = {"completed", "failed"}
FAULT_SCENARIOS = (
    "coordinator-loss",
    "worker-crash",
    "worker-drain",
    "broker-interruption",
    "cache-loss",
    "database-failover",
    "scaling",
)
ALL = ("baseline", *FAULT_SCENARIOS, "duplicate-delivery", "concurrency", "restore")


class AcceptanceError(Exception):
    pass


def load_targets(path=TARGETS):
    targets = json.loads(Path(path).read_text())
    missing = set(ALL) - set(targets["scenarios"]) - {"concurrency"}
    if missing:
        raise AcceptanceError(f"no declared target for {sorted(missing)}")
    return targets


# --- Invariants ---------------------------------------------------------------------------


def gate_violations(report_json):
    """Candidates that a report both selected and rejected. Absent fields mean none."""
    try:
        report = json.loads(report_json or "{}")
    except ValueError:
        return ["report_json is not JSON"]
    violations = []
    for candidate in report.get("candidates", []) if isinstance(report, dict) else []:
        if isinstance(candidate, dict) and candidate.get("selected") and candidate.get("reasons"):
            violations.append(str(candidate.get("candidate_id", candidate.get("id", "?"))))
    return violations


def check_tasks(first, second, completions, deadline_seconds, elapsed):
    """Invariants over two reads of every task's terminal result."""
    problems = []
    for task_id, result in first.items():
        if result is None:
            problems.append(f"{task_id}: not terminal within {deadline_seconds}s")
            continue
        if second.get(task_id) != result:
            problems.append(f"{task_id}: final result changed after it was terminal")
        if (count := completions.get(task_id, 0)) > 1:
            problems.append(f"{task_id}: {count} task_completed events")
        if violations := gate_violations(result.get("report_json")):
            problems.append(f"{task_id}: selected rejected candidates {violations}")
    late = [t for t, s in elapsed.items() if s is not None and s > deadline_seconds]
    problems += [f"{t}: took {elapsed[t]}s" for t in late]
    return problems


def latency_summary(elapsed):
    values = sorted(v for v in elapsed.values() if v is not None)
    if not values:
        return {"count": 0}
    p95 = values[min(len(values) - 1, int(round(0.95 * (len(values) - 1))))]
    span = max(values)
    return {
        "count": len(values),
        "p50_seconds": round(statistics.median(values), 1),
        "p95_seconds": round(p95, 1),
        "throughput_tasks_per_hour": round(len(values) * 3600 / span, 2) if span else None,
    }


# --- Work ----------------------------------------------------------------------------------


class Workload:
    """Submits example packages through the public endpoint and follows them."""

    def __init__(self, env, package=operations.SMOKE_PACKAGE, client=None):
        from compiler_optimizer.workers.package import read_package

        self.env = env
        self.package = read_package(package)
        if client is None:
            self.channel, self.client = operations.api_client(env, timeout=600)
        else:
            self.channel, self.client = None, client
        self.scratch = Path(tempfile.mkdtemp(prefix="acceptance-"))
        self.started = {}

    def close(self):
        if self.channel is not None:
            self.channel.close()

    def submit(self, request_file=None):
        from compiler_optimizer.client import prepare_upload

        request = (
            request_file or self.scratch / f"request-{len(self.started)}-{time.time_ns()}.json"
        )
        header = prepare_upload(self.package, request)
        self.client.submit(header, self.package.package_bundle)
        self.started.setdefault(header.meta.task_id, time.monotonic())
        return header.meta.task_id, request

    def submit_many(self, count):
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(count, 8)) as pool:
            return [task for task, _ in pool.map(lambda _: self.submit(), range(count))]

    def read(self, task_id):
        from compiler_optimizer.client import message_json

        return message_json(self.client.status(task_id))

    def wait_terminal(self, task_ids, deadline_seconds, *, poll=10, sleep=time.sleep):
        results, elapsed = {t: None for t in task_ids}, {t: None for t in task_ids}
        deadline = time.monotonic() + deadline_seconds
        while time.monotonic() < deadline and any(v is None for v in results.values()):
            for task_id in [t for t, v in results.items() if v is None]:
                try:
                    result = self.read(task_id)
                except Exception:  # noqa: BLE001 - outages during a fault are expected
                    continue
                if result.get("status") in TERMINAL:
                    results[task_id] = result
                    elapsed[task_id] = round(time.monotonic() - self.started[task_id], 1)
            if any(v is None for v in results.values()):
                sleep(poll)
        return results, elapsed


def completion_counts(env, task_ids, start, *, sleep=time.sleep):
    """task_completed events per task in the coordinator log, from Logs Insights."""
    if not task_ids:
        return {}
    group = env.config["control_plane"]["log_groups"]["coordinator"]
    rows = operations.insights(
        env.client("logs"),
        [group],
        'filter event = "task_completed" | stats count(*) as completions by task_id',
        start - datetime.timedelta(minutes=5),
        now() + datetime.timedelta(minutes=1),
        sleep=sleep,
    )
    wanted = set(task_ids)
    return {r["task_id"]: int(r["completions"]) for r in rows if r.get("task_id") in wanted}


# --- Faults and recovery -------------------------------------------------------------------


def wait_until(check, timeout, *, poll=10, sleep=time.sleep):
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        if check():
            return round(time.monotonic() - started, 1)
        sleep(poll)
    return None


def services_steady(env, names=None):
    plane = env.config["control_plane"]
    described = env.client("ecs").describe_services(
        cluster=plane["cluster"], services=names or plane["services"]
    )["services"]
    return all(
        s["runningCount"] == s["desiredCount"] and len(s["deployments"]) == 1 for s in described
    )


def hosts_in_service(env, exclude=()):
    described = operations.group(env)
    healthy = [
        i
        for i in operations.in_service(described)
        if i["InstanceId"] not in exclude and i["HealthStatus"] == "Healthy"
    ]
    return len(healthy) >= described["DesiredCapacity"]


def inject(env, scenario, *, sleep=time.sleep):
    """Start one fault; returns (description, recovered() check)."""
    ops = env.config["operations"]
    if scenario == "coordinator-loss":
        plane = env.config["control_plane"]
        ecs = env.client("ecs")
        tasks = ecs.list_tasks(cluster=plane["cluster"], serviceName="coordinator")["taskArns"]
        if not tasks:
            raise AcceptanceError("no coordinator task to stop")
        ecs.stop_task(
            cluster=plane["cluster"], task=tasks[0], reason="acceptance: coordinator loss"
        )
        sleep(15)
        return f"stopped {tasks[0].rsplit('/', 1)[-1]}", lambda: services_steady(
            env, ["coordinator"]
        )
    if scenario in ("worker-crash", "worker-drain"):
        hosts = operations.in_service(operations.group(env))
        if not hosts:
            raise AcceptanceError("no worker host in service")
        victim = hosts[0]["InstanceId"]
        if scenario == "worker-crash":
            # Outside Auto Scaling: no drain hook runs, exactly like a host failure.
            env.client("ec2").terminate_instances(InstanceIds=[victim])
        else:
            env.client("autoscaling").terminate_instance_in_auto_scaling_group(
                InstanceId=victim, ShouldDecrementDesiredCapacity=False
            )
        sleep(30)
        return f"terminated {victim}", lambda: hosts_in_service(env, exclude={victim})
    if scenario == "broker-interruption":
        mq = env.client("mq")
        mq.reboot_broker(BrokerId=ops["broker_id"])
        sleep(30)
        return (
            "rebooted broker",
            lambda: (
                mq.describe_broker(BrokerId=ops["broker_id"])["BrokerState"] == "RUNNING"
                and services_steady(env)
            ),
        )
    if scenario == "cache-loss":
        cache = env.client("elasticache")
        group = cache.describe_replication_groups(ReplicationGroupId=ops["cache_group_id"])[
            "ReplicationGroups"
        ][0]
        if len(group["MemberClusters"]) > 1:
            cache.test_failover(ReplicationGroupId=ops["cache_group_id"], NodeGroupId="0001")
            action = "cache failover"
        else:
            cache.reboot_cache_cluster(
                CacheClusterId=group["MemberClusters"][0], CacheNodeIdsToReboot=["0001"]
            )
            action = "cache reboot (single node: contents lost)"
        sleep(30)
        return (
            action,
            lambda: (
                cache.describe_replication_groups(ReplicationGroupId=ops["cache_group_id"])[
                    "ReplicationGroups"
                ][0]["Status"]
                == "available"
            ),
        )
    if scenario == "database-failover":
        rds = env.client("rds")
        identifier = ops["database_identifier"]
        rds.reboot_db_instance(
            DBInstanceIdentifier=identifier, ForceFailover=ops["multi_az_database"]
        )
        sleep(30)
        action = "forced Multi-AZ failover" if ops["multi_az_database"] else "database reboot"
        return (
            action,
            lambda: (
                rds.describe_db_instances(DBInstanceIdentifier=identifier)["DBInstances"][0][
                    "DBInstanceStatus"
                ]
                == "available"
                and services_steady(env)
            ),
        )
    if scenario == "scaling":
        described = operations.group(env)
        desired = described["DesiredCapacity"]
        autoscaling = env.client("autoscaling")
        target = min(desired + 1, described["MaxSize"])
        autoscaling.set_desired_capacity(
            AutoScalingGroupName=described["AutoScalingGroupName"], DesiredCapacity=target
        )
        wait_until(lambda: hosts_in_service(env), 1200, sleep=sleep)
        # Scale back in through the drain hook while the work is still running.
        autoscaling.set_desired_capacity(
            AutoScalingGroupName=described["AutoScalingGroupName"], DesiredCapacity=desired
        )
        sleep(30)

        def scaled_in():
            current = operations.group(env)
            return len(current["Instances"]) == desired and hosts_in_service(env)

        return f"scaled {desired} -> {target} -> {desired}", scaled_in
    raise AcceptanceError(f"{scenario} is not a fault scenario")


# --- Scenarios -----------------------------------------------------------------------------


def run_scenario(env, scenario, targets, workload, *, sleep=time.sleep, recheck_seconds=120):
    count = targets["tasks_per_scenario"]
    deadline = targets["task_deadline_seconds"]
    started_at = now()
    record = {"scenario": scenario, "started_at": started_at.isoformat()}
    recovery = 0.0
    if scenario == "duplicate-delivery":
        task_id, request = workload.submit()

        def resubmit(_):
            try:
                return workload.submit(request)[0]
            except Exception as error:  # noqa: BLE001 - refusing a duplicate is also correct
                code = getattr(error, "code", lambda: None)()
                return f"refused:{getattr(code, 'name', type(error).__name__)}"

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            again = list(pool.map(resubmit, range(3)))
        record["fault"] = "same request submitted 4 times"
        record["resubmissions"] = again
        others = {a for a in again if a != task_id and a != "refused:ALREADY_EXISTS"}
        if others:
            record["problems"] = [f"resubmission produced {sorted(others)}"]
        tasks = [task_id]
    elif scenario == "concurrency":
        count = targets["concurrency"]["submissions"]
        tasks = workload.submit_many(count)
        record["fault"] = f"{count} concurrent submissions"
    else:
        tasks = workload.submit_many(count)
        if scenario in FAULT_SCENARIOS:
            sleep(20)  # let the work reach workers before the fault
            fault_at = time.monotonic()
            description, recovered = inject(env, scenario, sleep=sleep)
            record["fault"] = description
            waited = wait_until(recovered, 3600, sleep=sleep)
            recovery = None if waited is None else round(time.monotonic() - fault_at, 1)
        else:
            record["fault"] = "none"
    results, elapsed = workload.wait_terminal(tasks, deadline, sleep=sleep)
    sleep(recheck_seconds)
    second = {t: workload.read(t) for t, r in results.items() if r is not None}
    completions = completion_counts(env, tasks, started_at, sleep=sleep)
    problems = record.get("problems", []) + check_tasks(
        results, second, completions, deadline, elapsed
    )
    target = targets["scenarios"].get(scenario, {}).get("max_recovery_seconds")
    if recovery is None:
        problems.append("did not recover within an hour")
    elif target is not None and recovery > target:
        problems.append(f"recovery {recovery}s exceeds the declared {target}s")
    latency = latency_summary(elapsed)
    if scenario == "concurrency":
        declared = targets["concurrency"]
        if latency.get("p95_seconds", float("inf")) > declared["max_p95_latency_seconds"]:
            problems.append(f"p95 {latency.get('p95_seconds')}s over the declared target")
        if (latency.get("throughput_tasks_per_hour") or 0) < declared[
            "min_throughput_tasks_per_hour"
        ]:
            problems.append("throughput below the declared target")
    record.update(
        tasks={
            t: {"status": (r or {}).get("status"), "seconds": elapsed[t]}
            for t, r in results.items()
        },
        recovery_seconds=recovery,
        declared_recovery_seconds=target,
        latency=latency,
        completion_events=completions,
        problems=problems,
        passed=not problems,
        finished_at=now().isoformat(),
    )
    return record


def restore_scenario(env, targets):
    started = time.monotonic()
    result = operations.restore_check(env, limit=None)
    seconds = round(time.monotonic() - started, 1)
    target = targets["scenarios"]["restore"]["max_recovery_seconds"]
    problems = [] if seconds <= target else [f"restore took {seconds}s, declared {target}s"]
    return {
        "scenario": "restore",
        "fault": "point-in-time restore into a separate instance",
        "recovery_seconds": seconds,
        "declared_recovery_seconds": target,
        "restore": result,
        "problems": problems,
        "passed": not problems,
    }


# --- Context: what ran where -----------------------------------------------------------------


def worker_context(env):
    """Instance identity and placement of the worker hosts during the run."""
    instances = [i["InstanceId"] for i in operations.group(env)["Instances"]]
    if not instances:
        return []
    described = env.client("ec2").describe_instances(InstanceIds=instances)
    hosts = []
    for reservation in described["Reservations"]:
        for instance in reservation["Instances"]:
            hosts.append(
                {
                    "instance_id": instance["InstanceId"],
                    "instance_type": instance["InstanceType"],
                    "architecture": instance.get("Architecture"),
                    "availability_zone": instance["Placement"]["AvailabilityZone"],
                    "image_id": instance["ImageId"],
                    "launch_time": str(instance["LaunchTime"]),
                }
            )
    return hosts


def run_context(env):
    return {
        "environment": env.name,
        "release": env.release(),
        "workers": worker_context(env),
        "capacity": env.config["capacity"],
        "cost_scope": env.config["cost"]["scope_tag"],
    }


def upload(env, directory, run):
    bucket = env.config["workers"]["evidence_bucket"]
    s3 = env.client("s3")
    keys = []
    for path in sorted(p for p in Path(directory).rglob("*") if p.is_file()):
        key = f"{env.name}/acceptance/{run}/{path.relative_to(directory).as_posix()}"
        s3.upload_file(str(path), bucket, key)
        keys.append(key)
    return f"s3://{bucket}/{env.name}/acceptance/{run}/ ({len(keys)} files)"


# --- Cloud evaluation (single- versus multi-agent) -------------------------------------------

EVALUATION_SCRIPT = """set -euo pipefail
cd /var/lib/compiler-worker
touch work/drain
for _ in $(seq 1 180); do systemctl is-active --quiet compiler-worker || break; sleep 5; done
systemctl stop compiler-worker
sudo -u compiler-worker env TMPDIR=/var/lib/compiler-worker/tmp \\
  /opt/compiler-worker/bin/python -m compiler_optimizer.evaluation evaluate \\
  --target {target} --trials {trials} --output /var/lib/compiler-worker/tmp/evaluation-{run}.json
aws s3 cp /var/lib/compiler-worker/tmp/evaluation-{run}.json \\
  s3://{bucket}/{environment}/evaluation/{run}/evaluation.json --only-show-errors
cp /etc/compiler-worker/host.json /var/lib/compiler-worker/tmp/host-{run}.json
aws s3 cp /var/lib/compiler-worker/tmp/host-{run}.json \\
  s3://{bucket}/{environment}/evaluation/{run}/host.json --only-show-errors
rm -f work/drain
systemctl start compiler-worker
"""


def evaluate(env, run, *, trials=3, timeout=10800, sleep=time.sleep):
    """Run the predeclared evaluation on one drained, standby worker host."""
    described = operations.group(env)
    hosts = operations.in_service(described)
    if not hosts:
        raise AcceptanceError("no worker host in service")
    instance = hosts[0]["InstanceId"]
    autoscaling, ssm = env.client("autoscaling"), env.client("ssm")
    group_name = described["AutoScalingGroupName"]
    # Standby takes the host out of service without shrinking capacity: another host keeps
    # serving, so the measurement host is not sharing its CPU with live work.
    autoscaling.enter_standby(
        InstanceIds=[instance],
        AutoScalingGroupName=group_name,
        ShouldDecrementDesiredCapacity=False,
    )
    started = now()
    try:
        script = EVALUATION_SCRIPT.format(
            target=env.config["workers"]["target"],
            trials=int(trials),
            run=run,
            bucket=env.config["workers"]["evidence_bucket"],
            environment=env.name,
        )
        command = ssm.send_command(
            InstanceIds=[instance],
            DocumentName="AWS-RunShellScript",
            Parameters={"commands": [script], "executionTimeout": [str(timeout)]},
            TimeoutSeconds=600,
            Comment=f"acceptance evaluation {run}",
        )["Command"]["CommandId"]
        deadline = time.monotonic() + timeout + 300
        while True:
            sleep(30)
            try:
                result = ssm.get_command_invocation(CommandId=command, InstanceId=instance)
            except ssm.exceptions.InvocationDoesNotExist:
                continue
            if result["Status"] not in ("Pending", "InProgress", "Delayed"):
                break
            if time.monotonic() > deadline:
                raise AcceptanceError(f"evaluation command {command} still running")
    finally:
        autoscaling.exit_standby(InstanceIds=[instance], AutoScalingGroupName=group_name)
    host = {}
    if result["Status"] == "Success":
        bucket = env.config["workers"]["evidence_bucket"]
        body = env.client("s3").get_object(
            Bucket=bucket, Key=f"{env.name}/evaluation/{run}/host.json"
        )["Body"]
        host = json.loads(body.read(16384))
    return {
        "scenario": "evaluate",
        "instance_id": instance,
        "host": host,
        "status": result["Status"],
        "started_at": started.isoformat(),
        "finished_at": now().isoformat(),
        "evidence": f"s3://{env.config['workers']['evidence_bucket']}/{env.name}/evaluation/{run}/",
        "model_usage": "deterministic agents (MODEL_PROVIDER=none) unless enable_bedrock",
        "passed": result["Status"] == "Success",
        "problems": []
        if result["Status"] == "Success"
        else [result.get("StandardErrorContent", "")[-2000:]],
    }


# --- Cost -----------------------------------------------------------------------------------


def cost(env, start, end):
    """Actual infrastructure cost for the run window, by service, from Cost Explorer.
    Separate from sandbox budgets. Cost Explorer lags by up to a day."""
    explorer = env.session.client("ce", region_name="us-east-1")
    day = datetime.timedelta(days=1)
    response = explorer.get_cost_and_usage(
        TimePeriod={"Start": start.date().isoformat(), "End": (end.date() + day).isoformat()},
        Granularity="DAILY",
        Metrics=["UnblendedCost"],
        Filter={"Tags": {"Key": "CostScope", "Values": [env.config["cost"]["scope_tag"]]}},
        GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
    )
    services = {}
    for period in response["ResultsByTime"]:
        for group in period["Groups"]:
            amount = float(group["Metrics"]["UnblendedCost"]["Amount"])
            services[group["Keys"][0]] = round(services.get(group["Keys"][0], 0) + amount, 4)
    return {
        "window": [start.isoformat(), end.isoformat()],
        "granularity": "daily (whole days covering the window)",
        "by_service_usd": services,
        "total_usd": round(sum(services.values()), 2),
    }


# --- Command line ------------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="./project acceptance",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("scenario", choices=(*ALL, "evaluate", "all", "cost"))
    parser.add_argument("--env", choices=("dev", "staging"), default="staging")
    parser.add_argument("--run", help="run name (default: UTC timestamp); cost: the run to price")
    parser.add_argument("--trials", type=int, default=3, help="evaluate: trials per workload")
    parser.add_argument("--no-upload", action="store_true")
    parser.add_argument(
        "--i-understand-this-injects-faults",
        dest="confirmed",
        action="store_true",
        help="required for fault scenarios",
    )
    args = parser.parse_args(argv)
    run = args.run or stamp()
    directory = RUNS / args.env / run
    try:
        env = Environment(args.env)
        if env.config["retention"]["data_protection"] == "retain":
            raise AcceptanceError("acceptance refuses retained environments; use staging or dev")
        if args.scenario == "cost":
            summary = json.loads((directory / "summary.json").read_text())
            result = cost(
                env,
                datetime.datetime.fromisoformat(summary["started_at"]),
                datetime.datetime.fromisoformat(summary["finished_at"]),
            )
            write_record(directory / "cost.json", result)
            print(json.dumps(result, indent=2))
            return 0
        scenarios = ALL if args.scenario == "all" else (args.scenario,)
        injects = set(scenarios) & {*FAULT_SCENARIOS, "evaluate"}
        if injects and not args.confirmed:
            raise AcceptanceError(
                f"{sorted(injects)} disrupt {args.env}; "
                "rerun with --i-understand-this-injects-faults"
            )
        targets = load_targets()
        write_record(directory / "targets.json", targets)
        started = now()
        write_record(directory / "context-before.json", run_context(env))
        records = []
        workload = None
        try:
            for scenario in scenarios:
                print(f"== {scenario}", flush=True)
                if scenario == "restore":
                    record = restore_scenario(env, targets)
                elif scenario == "evaluate":
                    record = evaluate(env, run, trials=args.trials)
                else:
                    workload = workload or Workload(env)
                    record = run_scenario(env, scenario, targets, workload)
                write_record(directory / f"{scenario}.json", record)
                records.append(record)
                print(f"   {'PASS' if record['passed'] else 'FAIL'} {record.get('problems', [])}")
        finally:
            if workload is not None:
                workload.close()
        summary = {
            "run": run,
            "environment": args.env,
            "started_at": started.isoformat(),
            "finished_at": now().isoformat(),
            "scenarios": {
                r["scenario"]: {
                    "passed": r["passed"],
                    "recovery_seconds": r.get("recovery_seconds"),
                    "declared_recovery_seconds": r.get("declared_recovery_seconds"),
                    "problems": r.get("problems", []),
                }
                for r in records
            },
            "passed": all(r["passed"] for r in records),
            "next": f"after ~24 h: ./project acceptance cost --env {args.env} --run {run}",
        }
        write_record(directory / "context-after.json", run_context(env))
        write_record(directory / "summary.json", summary)
        if not args.no_upload:
            summary["uploaded"] = upload(env, directory, run)
            write_record(directory / "summary.json", summary)
        print(json.dumps(summary, indent=2))
        return 0 if summary["passed"] else 1
    except (AcceptanceError, OpsError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
