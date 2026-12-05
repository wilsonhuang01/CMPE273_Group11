# The web frontend on AWS, and removing everything

This adds the browser workspace (`python -m compiler_optimizer.web`) to an AWS
environment and gives one command that removes the whole deployment again. It builds on
the [AWS foundation](aws-infrastructure.md), [image releases](releases.md) and the
[control plane and workers](aws-deployment.md).

## What runs

[web.tf](../infra/aws/environment/web.tf)

```
browser ──HTTPS──▶ ALB (+ WAF per-IP rate limit) ──HTTP──▶ web task (Fargate, private)
                     :80 redirects to :443                   │ gRPC + TLS + bearer token
                                                             ▼
                                         coordinator.<env>.cmpe273-optimizer.internal:50051
```

- **One Fargate task** from the release's `app` image, with the entry point
  `python -m compiler_optimizer.web`. It runs as non-root with a read-only root filesystem
  and all capabilities dropped, in the private service subnets with no public IP.
- **Server-side secrets only.** ECS injects the `optimizer-api-token` and the internal CA.
  The browser only calls `/api/v1` on the same origin. It never holds AWS or optimizer
  credentials and never reaches the broker, cache, database or bucket.
- **Ledger on EFS.** The adapter's SQLite ledger (submission identities and retries)
  lives on an encrypted EFS access point, so it survives task replacement. SQLite supports
  one writer, so the service runs exactly one task. A deployment stops the old task before
  starting the new one, which means a short outage on each deploy.
- **Load balancer.** It is internet-facing, uses TLS 1.2+ with an ACM certificate for
  `web_domain_name`, and redirects HTTP to HTTPS. Its health check is `/healthz`, which
  only shows that the process is alive. `/readyz` stays 503 until submissions are enabled,
  and the page itself explains an outage better than a missing site would.
- **Open to everyone, within limits.** The page has no login and `web_allowed_cidrs`
  defaults to `0.0.0.0/0`. Spending is bounded by the AWS WAF limit per client IP
  (`web_rate_limit`, default 2000 requests per 5 minutes; an open task page polls about
  every 2 s, roughly 150 requests, and visitors on one campus network share an IP), the
  adapter's limit of 8 concurrent requests, one job per worker, and the worker Auto
  Scaling maximum (staging: 2 hosts).
- **Submissions stay disabled until proven.** The adapter enables Run only when a
  capability record names its coordinator and shows native C17 execution. On AWS that
  record lives in the SSM parameter `/cmpe273-optimizer/<env>/web-capability`. It starts
  as `pending`. `./project ops web-capability --env <env>` runs a real end-to-end task
  through the operator API and publishes the record only if that task completed on a
  serving coordinator, then restarts the web task. `--withdraw` disables submissions
  again.
- **Releases.** `./project release deploy` rolls `web` together with the other services
  (it is listed in `control_plane.services`), and TLS rotation restarts it as well.
- **Alarms.** Unhealthy web targets and target 5xx responses notify the alarm topic.

The image now installs the `postgres` and `web` extras and ships the bundled examples
(`WEB_EXAMPLES_DIRECTORY`). Before this, the image had only `bedrock`, so the coordinator
had no PostgreSQL driver for RDS.

## Settings

These go in the git-ignored `infra/aws/config/local.tfvars.json`:

| Key | Meaning |
|---|---|
| `web_domain_name` | for example `optimizer.example.com`; empty means no frontend |
| `web_hosted_zone_id` | Route 53 zone; Terraform issues the certificate and creates the record |
| `web_certificate_arn` | instead of a zone, an existing ACM certificate (create DNS yourself) |
| `web_allowed_cidrs` | default `["0.0.0.0/0"]` |

`web_rate_limit` and `web_task_size` are ordinary variables with defaults.

Example:

```json
{
  "cost_owner": "cmpe273-group11",
  "budget_alert_emails": ["you@example.com"],
  "alarm_emails": ["you@example.com"],
  "web_domain_name": "optimizer.example.com",
  "web_hosted_zone_id": "Z0123456789ABCDEFGHIJ",
  "api_allowed_cidrs": ["203.0.113.7/32"],
  "api_domain_name": "optimizer-api.example.com",
  "api_hosted_zone_id": "Z0123456789ABCDEFGHIJ"
}
```

The operator gRPC API (`api_*`) is separate from the frontend. Keep it restricted to your
own network. `ops smoke`, `ops web-capability` and `acceptance` use it.

## Admin dashboard

`https://<web domain>/admin` shows recent runs, model calls and estimated cost, and
sets the Bedrock model for new tasks ([website-web-service.md](website-web-service.md#admin-dashboard)).
It uses HTTP Basic authentication: user `admin`, with the password in the
`web-admin-password` secret, which `./project infra up` generates:

```sh
aws secretsmanager get-secret-value --secret-id cmpe273-optimizer/<env>/web-admin-password --query SecretString --output text
```

To read model calls, the web task holds the agent API token and the internal CA, and
the agents' security group accepts gRPC from the web group as well as the coordinator.
The agents' IAM policy (`bedrock_model_patterns`) covers every model the selector offers.
Bedrock bills on-demand models per token, so the options cost nothing until a task uses
one.

## Start to finish

Releasing from your own machine needs no GitHub settings. The steps below use it;
[image releases](releases.md) describes the GitHub Actions alternative.

| # | Step | Who |
|---|---|---|
| 1 | AWS credentials for the account (`aws sts get-caller-identity`), Terraform ≥ 1.5, Docker on a machine that matches the workers' architecture (arm64 for staging) | operator |
| 2 | `infra/aws/config/backend.json` for the state bucket (`./project infra bootstrap`, or point it at the existing bucket) | operator |
| 3 | `local.tfvars.json` as above | operator |
| 4 | `./project infra release-up` (ECR repositories and the evidence bucket) | operator |
| 5 | Commit, then `./project release local --env staging`: build, test, push, scan and promote. Before the environment exists this only promotes, which costs only ECR storage | operator |
| 6 | `./project infra plan --env staging`, review `var/infra/staging-apply.txt`, then `./project infra up --env staging`. Services start directly on the promoted release | operator |
| 7 | Confirm the SNS subscription emails; activate the `CostScope` cost allocation tag in Billing | **email owner / account admin** |
| 8 | `./project ops status --env staging` and `./project ops smoke --env staging` | operator |
| 9 | `./project ops web-capability --env staging`, then open the `web` URL that `ops status` prints | operator |

For later releases, bump `version` in `pyproject.toml`, commit, and run
`./project release local --env staging`, which deploys and verifies.

## Removing everything

```sh
./project infra destroy-all                    # environments + release stack; keeps evidence and state
./project infra destroy-all --delete-evidence  # also the evidence bucket
./project infra destroy-all --delete-evidence --delete-state   # nothing left at all
./project infra leftovers                      # anything of the project still in the region
```

`destroy-all` asks once, then shows each saved destroy plan and asks again (`--yes`
skips the prompts). Production needs `--confirm-protected production`. For each
environment it destroys the Terraform stack, which includes the web load balancer,
certificate, DNS record, WAF and EFS, and then removes what was created outside
Terraform:

- the release pointer;
- the task definition revisions that releases registered;
- manual database snapshots;
- the log groups that AWS creates on its own.

It then empties the ECR repositories and destroys the release stack. By default the
evidence bucket is detached from Terraform and kept. `--delete-state` finally empties
and removes the Terraform state bucket and lock table, and deletes `backend.json`.
`leftovers` reports anything still tagged `Project=cmpe273-optimizer` or named after the
project. KMS keys stay in their 7-day (30-day in production) pending deletion window,
cost nothing, and are not listed.

To remove only part of it:

```sh
./project infra down --env staging                        # one environment
./project infra release-down --delete-images              # release stack, keeps evidence...
./project infra release-down --delete-images --keep-evidence   # ...detached from Terraform
```

## Cost (staging, us-west-2, rough)

The control plane, data services, endpoints and one c7g.large worker cost about
$250–300/month while running. The frontend adds about $16 (load balancer), $9 (the
Fargate task), $6 (WAF) and a few cents (EFS). The staging budget is $420/month (the Amazon MQ broker alone is about $100). Run
`destroy-all` when you are not using it.

## Limits

- Staging was first created on 2026-12-04 (release 0.1.0); `ops smoke` and
  `ops web-capability` completed a real task in about 7.5 minutes. A brand-new
  environment's first worker can start before the coordinator exists and stop after one
  failed registration; replace that host (or let the launch hook time out) and the next
  one registers.
- A single web task is a single point of failure for the frontend, but not for
  submitted work: tasks continue in the control plane, and retries reuse the ledger after
  the replacement task starts.
- The capability record shows one successful task at the time it was published. Re-run
  `ops web-capability` after changing the worker architecture or the compiler image.
