# Running the optimizer in AWS (actions T, U, V and W)

This builds on the [AWS foundation and data services](aws-infrastructure.md) (Q, R) and
[image releases](releases.md) (S). Everything below is defined in Terraform and tooling,
and checked offline (`./project infra check`, `tests/test_cloud_deployment.py`). **None of
it has been applied to an AWS account yet.** The step-by-step first-time setup, including
everything that needs an account, a domain or GitHub settings, is in
[aws-setup-guide.html](aws-setup-guide.html).

## Control plane on ECS (T)

[control_plane.tf](../infra/aws/environment/control_plane.tf), [api.tf](../infra/aws/environment/api.tf)

| Service | Runs | Reached by |
|---|---|---|
| `coordinator` | intake, transfer, fleet RPC, dispatcher (`EXECUTION_BACKEND=remote`) | load balancer, scheduler, workers |
| `scheduler` | fleet scheduling loop | — |
| `agent-<role>` × 6 | agent RPC services (deterministic unless `enable_bedrock`; staging calls `bedrock_model_id`, Claude Sonnet 4.6) | coordinator only |

- **Fargate, private subnets, no public IPs.** Tasks run as non-root with a read-only
  root filesystem, all Linux capabilities dropped, and no Docker socket. Sandboxes run
  only on the EC2 workers.
- **Discovery and TLS.** Cloud Map names `<service>.<env>.cmpe273-optimizer.internal`.
  `./project infra up` creates an internal CA in memory, signs a coordinator and an
  agent certificate, stores them in Secrets Manager and the CA certificate in
  `/cmpe273-optimizer/<env>/internal-ca`, then discards the CA key. Tasks receive the
  material as secrets (`*_PEM`), which [tls_material.py](../src/compiler_optimizer/runtime/tls_material.py)
  writes to a private tmpfs directory. Rotate with `./project infra rotate --secret tls`.
- **Client endpoint.** With `api_allowed_cidrs` set (in the git-ignored local tfvars), an
  internet-facing Application Load Balancer accepts HTTPS/2 gRPC on 443 from those
  networks only (`0.0.0.0/0` is refused), with TLS 1.2+ and an ACM certificate for
  `api_domain_name`. Give Terraform a Route 53 zone (`api_hosted_zone_id`) and it issues the
  certificate and DNS record. Otherwise give it `api_certificate_arn` and create the DNS
  record yourself.
- **Authentication.** Every RPC needs the `optimizer-api-token` bearer token and is refused
  with `UNAUTHENTICATED` before any task data is read. The one exception is
  `grpc.health.v1.Health/Check` ([grpc_health.py](../src/compiler_optimizer/runtime/grpc_health.py)),
  which returns only SERVING or NOT_SERVING. The load balancer uses it as its health check.
- **Rolling deployment.** Minimum healthy 100%, maximum 200%, and the deployment circuit
  breaker with rollback. Targets drain for 30 s, and tasks get 30 s to stop. State lives in
  RDS, S3 and the broker, so replacing a task loses no committed work. Several coordinators
  run as hot standbys with fenced database claims.
- **Images.** Task definitions use the digests in the release pointer. Before the first
  release every service has desired count 0. `./project release deploy --env <env>`
  registers revisions with the promoted digest, waits for every rollout to finish, and
  checks that every coordinator target passes the load balancer health check.

The browser frontend runs as one more ECS service (`web`); see
[the web frontend on AWS](aws-web-frontend.md).

## Worker hosts on EC2 (U)

[workers.tf](../infra/aws/environment/workers.tf), [worker-user-data.sh.tftpl](../infra/aws/environment/templates/worker-user-data.sh.tftpl)

- An Auto Scaling group per environment on Amazon Linux 2023 for `worker_architecture`,
  with on-demand non-burstable instances only (CPU credits distort measurements). The
  group sizes come from `worker_capacity` and stay at 0 until a release exists.
- **Bootstrap.** Each host reads the release pointer and pulls the app and compiler images
  by digest. It installs the worker natively from the wheels inside the app image (so
  sandbox bind mounts use host paths), and runs it under systemd as `compiler-worker`.
  The worker registers its real identity: instance ID, type, zone, AMI, CPU model,
  release and compiler digest. The launch lifecycle hook keeps a host out of service
  until its worker is ready, and abandons the launch on failure.
- **Isolation.** IMDSv2 only, hop limit 1, so containers cannot reach instance
  credentials. Sandboxes keep `--network none`, seccomp, cgroup, output and watchdog
  limits. The Docker daemon runs with `no-new-privileges`, no inter-container traffic and
  `live-restore`. The API token sits in a `0640 root:compiler-worker` file. There is no
  SSH and no public address; Session Manager provides shell access.
- **Drain.** Scale-in, instance refresh and `./project ops replace-worker` trigger the
  termination hook. The host agent creates `work/drain`, the worker finishes its active
  lease and exits, and termination continues (up to `worker_drain_seconds`). Work a crashed
  host leaves behind is fenced and reassigned by the coordinator, as before.
- **Health.** A host whose worker stays unready for five minutes marks itself unhealthy
  and is replaced.
- **Measurement separation.** Generation runs on Fargate (agents), not on workers. Each
  worker runs one job at a time, and per-engine measurement windows keep other work off an
  engine while it is being measured.

## Monitoring, backups and operations (V)

[monitoring.tf](../infra/aws/environment/monitoring.tf), [cloudwatch.py](../src/compiler_optimizer/monitoring/cloudwatch.py), [operations.py](../tools/operations.py)

- **Logs.** One JSON object per line, in KMS-encrypted log groups per service plus
  `/cmpe273-optimizer/<env>/workers`. Retention follows `log_retention_days`.
  A data-protection policy masks AWS secret keys and private keys if one ever appears.
- **Metrics.** Every service writes CloudWatch Embedded Metric Format lines from the same
  collectors as `/metrics` (namespace `CMPE273/Optimizer`). That needs no agent, scraper
  or IAM permission. Counters are sent as deltas. The dashboard `cmpe273-optimizer-<env>`
  mirrors the Grafana views.
- **Prometheus and Grafana** ([observability.tf](../infra/aws/environment/observability.tf),
  [prepare.py](../monitoring/aws/prepare.py)). With `enable_monitoring_ui` (on in
  staging) the local stack also runs on AWS, as one Fargate task:
  `https://grafana.<web domain>` and `https://prometheus.<web domain>`. The web load
  balancer forwards these host names only from `monitoring_allowed_cidrs` (default
  `api_allowed_cidrs`); every other address gets 403. Grafana's login is `admin`, with the
  password in the `grafana-admin-password` secret:
  `aws secretsmanager get-secret-value --secret-id cmpe273-optimizer/<env>/grafana-admin-password --query SecretString --output text`.
  - Prometheus scrapes the same `optimizer-services` and `optimizer-agents` jobs and alert
    rules as locally. It finds the ECS services through Cloud Map and the worker hosts
    through the EC2 API (an `ec2` interface endpoint).
  - Grafana loads the local dashboard. Amazon MQ has no Prometheus endpoint, so the
    queue-depth panel reads `AWS/AmazonMQ` from a CloudWatch data source instead.
  - Prometheus keeps 7 days on the task's ephemeral storage. A replaced task starts empty;
    CloudWatch keeps the history. Upstream images are pinned in `compose.yaml` and copied
    into ECR by `./project release mirror-monitoring --env <env>`, before `infra up`.
    Grafana 13 downloads its Prometheus data source at startup, which the task cannot do,
    so the mirrored Grafana image has it built in (`GRAFANA_PLUGINS` in
    `tools/release.py`, [grafana.Dockerfile](../monitoring/aws/grafana.Dockerfile)).
  - Cost: about $15 a month for the task and about $7 for the `ec2` endpoint.
- **Alarms** (only once a release is deployed), to an encrypted SNS topic that emails
  `alarm_emails`:

  | Alarm | Fires on |
  |---|---|
  | Queue age | oldest active task over `oldest_task_seconds` |
  | Dependency outages | a coordinator dependency (broker, cache, storage, agents) down for 3 min |
  | Dispatcher liveness | no live dispatcher |
  | Leases | stale assigned workers, expired-lease retries, heartbeat age |
  | Worker capacity | in-service hosts without a fresh registered worker |
  | Sandbox cleanup | unconfirmed cleanup for 15 min, or a task ending on it |
  | Errors | tracebacks or failed sandbox operations in any log |
  | Model usage/cost | model calls or tokens per hour over budget; the AWS Budget notifies the same topic |
  | Services and endpoint | ECS running < desired, unhealthy targets, load balancer 5xx |
  | Database | low storage, high CPU |

- **Operations** (`./project ops <command> --env <env>`): `status`, `trace --task-id`
  (submission to final decision and worker evidence, through Logs Insights), `snapshot`,
  `restore-check`, `replace-worker`, `refresh-workers`, `preserve-evidence`, `smoke`,
  `alarm-test` and `web-capability`.
- **Backups and restore.** RDS automated backups (`backup_retention_days`) with
  point-in-time restore. S3 versioning, plus Object Lock in production. Artifacts are
  content-addressed and never overwritten or expired while live, so a restored database
  plus the live bucket is a consistent set. `restore-check` proves it: it restores into a
  separate instance, then checks from inside the VPC that every referenced artifact exists
  with its recorded size, and deletes the instance.
- **Evidence.** The release stack's account-level bucket
  `cmpe273-optimizer-evidence-<account>-<region>` survives environment teardown.
  `preserve-evidence`, acceptance runs and cloud evaluations write to `<env>/...` there.
- **Runbooks.** Credential rotation: `./project infra rotate --secret broker|cache|database|tls|all`.
  Deployment rollback: `./project release rollback` then `deploy`. Worker replacement:
  `ops replace-worker`. Cleanup: `ops preserve-evidence`, then `./project infra down`, or
`./project infra destroy-all` to remove the whole deployment.

## Failover, scaling and cloud performance (W)

[acceptance.py](../tools/acceptance.py), [acceptance-targets.json](../infra/aws/config/acceptance-targets.json)

`./project acceptance <scenario> --env staging --i-understand-this-injects-faults` submits
real work, injects one fault while it runs, and measures recovery against the declared
targets. Scenarios: `baseline`, `coordinator-loss`, `worker-crash`, `worker-drain`,
`broker-interruption`, `cache-loss`, `database-failover`, `duplicate-delivery`, `scaling`,
`concurrency`, `restore`, `evaluate` (the single- versus multi-agent evaluation on a
drained standby host), and `all`. For each task it checks that it finishes within the
deadline, that its result is identical when read again minutes later, that the logs show
at most one `task_completed` event, and that no rejected candidate was selected. Evidence
(targets, context with digests and instance identity, per-scenario records, summary) goes
to `var/acceptance/<env>/<run>/` and the evidence bucket. `acceptance cost` adds the
actual tagged infrastructure cost for the run window about a day later. The tool refuses
retained environments.

## Limits

- Nothing here has run in AWS: no plan or apply against an account, no image release,
  no acceptance run. Recovery targets are declarations until measured.
- `duplicate-delivery` exercises idempotent intake through the API. Broker-level
  redelivery remains covered by the local failure-injection tests.
- A Fargate ephemeral volume is assumed to keep the image's directory ownership for the
  state paths. Check this on the first deploy (the healthcheck fails otherwise).
- The GPU pool (X) is not part of this work.
