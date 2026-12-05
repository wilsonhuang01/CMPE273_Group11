# Web frontend: the browser workspace and its /api/v1 adapter (python -m
# compiler_optimizer.web), from the same release image as the control plane.
#
# Browsers reach one Fargate task through an internet-facing Application Load Balancer
# (HTTPS only; HTTP redirects). The task calls the coordinator over the private Cloud Map
# name with TLS and the operator bearer token, both injected server-side, so the browser
# never holds AWS or optimizer credentials and never reaches RabbitMQ, Redis, RDS or S3.
#
# The adapter's ledger (submission identities and retries) is SQLite, which supports one
# writer. It lives on EFS so it survives task replacement, and the service runs exactly
# one task: a deployment stops the old task before starting the new one.
#
# The page has no login. web_allowed_cidrs (default: everyone), the AWS WAF per-IP rate
# limit, the adapter's own concurrency limit and the worker Auto Scaling ceiling bound
# what visitors can make the environment spend.
#
# Submissions stay disabled until the operator publishes a capability record for this
# environment (`./project ops web-capability`), proven by a real end-to-end task.
#
# Without web_domain_name nothing here exists.

locals {
  web_port  = 8080
  web_state = "/var/lib/compiler-web"
  web_certificate = (
    !local.web_enabled ? "" :
    local.web_zone ? aws_acm_certificate_validation.web[0].certificate_arn : var.web_certificate_arn
  )
  web_environment = {
    AWS_REGION              = var.region
    WEB_HOST                = "0.0.0.0"
    WEB_PORT                = tostring(local.web_port)
    WEB_OPTIMIZER_ENDPOINT  = local.coordinator_rpc
    WEB_OPTIMIZER_TLS       = "true"
    WEB_OPTIMIZER_TOKEN_ENV = "OPTIMIZER_API_TOKEN"
    WEB_LEDGER              = "${local.web_state}/ledger.sqlite3"
    TLS_MATERIAL_DIRECTORY  = "/tmp/tls"
    WEB_RUNTIME_DIRECTORY   = "/tmp/web"
    # Only the web load balancer can reach the task (security group), so its
    # X-Forwarded-Proto is trusted; same-origin checks then see https://.
    FORWARDED_ALLOW_IPS = "*"
    # The admin dashboard reads recent model calls from each agent service.
    AGENT_ENDPOINTS = local.agent_endpoints
    AGENT_TLS       = "true"
  }
}

# --- Capability record ------------------------------------------------------------------

resource "aws_ssm_parameter" "web_capability" {
  count       = local.web_enabled ? 1 : 0
  name        = "/${var.project}/${var.environment}/web-capability"
  description = "Observed native capability that enables web submissions (./project ops web-capability)"
  type        = "String"
  tier        = "Standard"
  value       = "pending: run ./project ops web-capability"
  lifecycle {
    ignore_changes = [value]
  }
}

data "aws_iam_policy_document" "execution_web" {
  count = local.web_enabled ? 1 : 0
  statement {
    sid       = "CapabilityRecord"
    actions   = ["ssm:GetParameters"]
    resources = [aws_ssm_parameter.web_capability[0].arn]
  }
}

resource "aws_iam_role_policy" "execution_web" {
  count  = local.web_enabled ? 1 : 0
  name   = "inject-web-capability"
  role   = aws_iam_role.execution["web"].id
  policy = data.aws_iam_policy_document.execution_web[0].json
}

# --- Ledger storage (EFS) --------------------------------------------------------------

resource "aws_security_group" "web_storage" {
  count       = local.web_enabled ? 1 : 0
  name        = "${local.name}-web-storage"
  description = "Web ledger file system (${var.environment})"
  vpc_id      = aws_vpc.main.id
  tags        = { Name = "${local.name}-web-storage" }
}

resource "aws_vpc_security_group_ingress_rule" "web_storage" {
  count                        = local.web_enabled ? 1 : 0
  security_group_id            = aws_security_group.web_storage[0].id
  referenced_security_group_id = aws_security_group.workload["web"].id
  ip_protocol                  = "tcp"
  from_port                    = 2049
  to_port                      = 2049
  description                  = "NFS from web tasks"
}

resource "aws_efs_file_system" "web" {
  count            = local.web_enabled ? 1 : 0
  creation_token   = "${local.name}-web"
  encrypted        = true
  kms_key_id       = aws_kms_key.data.arn
  performance_mode = "generalPurpose"
  throughput_mode  = "bursting"
  tags             = { Name = "${local.name}-web", DataClass = "web-ledger" }
}

resource "aws_efs_backup_policy" "web" {
  count          = local.web_enabled ? 1 : 0
  file_system_id = aws_efs_file_system.web[0].id
  backup_policy {
    status = local.retain ? "ENABLED" : "DISABLED"
  }
}

resource "aws_efs_mount_target" "web" {
  for_each        = local.web_enabled ? { for index, id in local.subnet_ids.service : tostring(index) => id } : {}
  file_system_id  = aws_efs_file_system.web[0].id
  subnet_id       = each.value
  security_groups = [aws_security_group.web_storage[0].id]
}

resource "aws_efs_access_point" "web" {
  count          = local.web_enabled ? 1 : 0
  file_system_id = aws_efs_file_system.web[0].id
  posix_user {
    uid = 10001
    gid = 10001
  }
  root_directory {
    path = "/web"
    creation_info {
      owner_uid   = 10001
      owner_gid   = 10001
      permissions = "0700"
    }
  }
  tags = { Name = "${local.name}-web" }
}

data "aws_iam_policy_document" "web_storage" {
  count = local.web_enabled ? 1 : 0
  statement {
    sid       = "WebTasksThroughTheAccessPoint"
    actions   = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"]
    resources = [aws_efs_file_system.web[0].arn]
    principals {
      type        = "AWS"
      identifiers = [aws_iam_role.task["web"].arn]
    }
    condition {
      test     = "StringEquals"
      variable = "elasticfilesystem:AccessPointArn"
      values   = [aws_efs_access_point.web[0].arn]
    }
  }
  statement {
    sid       = "EncryptedTransportOnly"
    effect    = "Deny"
    actions   = ["*"]
    resources = [aws_efs_file_system.web[0].arn]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_efs_file_system_policy" "web" {
  count          = local.web_enabled ? 1 : 0
  file_system_id = aws_efs_file_system.web[0].id
  policy         = data.aws_iam_policy_document.web_storage[0].json
}

# --- Load balancer ---------------------------------------------------------------------

resource "aws_security_group" "web_lb" {
  count       = local.web_enabled ? 1 : 0
  name        = "${local.name}-web-lb"
  description = "Web frontend load balancer (${var.environment})"
  vpc_id      = aws_vpc.main.id
  tags        = { Name = "${local.name}-web-lb" }
}

resource "aws_vpc_security_group_ingress_rule" "web_lb" {
  for_each = local.web_enabled ? {
    for pair in setproduct(var.web_allowed_cidrs, [80, 443]) : "${pair[0]}-${pair[1]}" => pair
  } : {}
  security_group_id = aws_security_group.web_lb[0].id
  cidr_ipv4         = each.value[0]
  ip_protocol       = "tcp"
  from_port         = each.value[1]
  to_port           = each.value[1]
  description       = each.value[1] == 443 ? "HTTPS from browsers" : "HTTP from browsers (redirected to HTTPS)"
}

resource "aws_vpc_security_group_egress_rule" "web_lb" {
  count                        = local.web_enabled ? 1 : 0
  security_group_id            = aws_security_group.web_lb[0].id
  referenced_security_group_id = aws_security_group.workload["web"].id
  ip_protocol                  = "tcp"
  from_port                    = local.web_port
  to_port                      = local.web_port
  description                  = "HTTP to web tasks"
}

resource "aws_vpc_security_group_ingress_rule" "web_from_lb" {
  count                        = local.web_enabled ? 1 : 0
  security_group_id            = aws_security_group.workload["web"].id
  referenced_security_group_id = aws_security_group.web_lb[0].id
  ip_protocol                  = "tcp"
  from_port                    = local.web_port
  to_port                      = local.web_port
  description                  = "web-http-from-load-balancer"
}

resource "aws_acm_certificate" "web" {
  count             = local.web_enabled && local.web_zone ? 1 : 0
  domain_name       = var.web_domain_name
  validation_method = "DNS"
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "web_validation" {
  for_each = local.web_enabled && local.web_zone ? {
    for option in aws_acm_certificate.web[0].domain_validation_options : option.domain_name => option
  } : {}
  zone_id         = var.web_hosted_zone_id
  name            = each.value.resource_record_name
  type            = each.value.resource_record_type
  records         = [each.value.resource_record_value]
  ttl             = 300
  allow_overwrite = true
}

resource "aws_acm_certificate_validation" "web" {
  count                   = local.web_enabled && local.web_zone ? 1 : 0
  certificate_arn         = aws_acm_certificate.web[0].arn
  validation_record_fqdns = [for record in aws_route53_record.web_validation : record.fqdn]
}

resource "aws_lb" "web" {
  count                      = local.web_enabled ? 1 : 0
  name                       = substr("${local.name}-web", 0, 32)
  internal                   = false
  load_balancer_type         = "application"
  subnets                    = [for subnet in aws_subnet.ingress : subnet.id]
  security_groups            = [aws_security_group.web_lb[0].id]
  drop_invalid_header_fields = true
  enable_deletion_protection = local.retain
  # Package uploads and verified result downloads stream for up to the transfer limit.
  idle_timeout = 300
  tags         = { Name = "${local.name}-web" }
}

resource "aws_lb_target_group" "web" {
  count                = local.web_enabled ? 1 : 0
  name                 = substr("${local.name}-web", 0, 32)
  port                 = local.web_port
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = aws_vpc.main.id
  deregistration_delay = 30

  # Liveness only: /readyz is 503 until a capability record exists and the coordinator
  # answers, and a frontend that explains the outage is better than no frontend.
  health_check {
    enabled             = true
    protocol            = "HTTP"
    path                = "/healthz"
    matcher             = "200"
    interval            = 15
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener" "web_https" {
  count             = local.web_enabled ? 1 : 0
  load_balancer_arn = aws_lb.web[0].arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = local.web_certificate

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.web[0].arn
  }
}

resource "aws_lb_listener" "web_http" {
  count             = local.web_enabled ? 1 : 0
  load_balancer_arn = aws_lb.web[0].arn
  port              = 80
  protocol          = "HTTP"

  default_action {
    type = "redirect"
    redirect {
      port        = "443"
      protocol    = "HTTPS"
      status_code = "HTTP_301"
    }
  }
}

resource "aws_route53_record" "web" {
  count   = local.web_enabled && local.web_zone ? 1 : 0
  zone_id = var.web_hosted_zone_id
  name    = var.web_domain_name
  type    = "A"
  alias {
    name                   = aws_lb.web[0].dns_name
    zone_id                = aws_lb.web[0].zone_id
    evaluate_target_health = true
  }
}

# --- Per-client rate limit (AWS WAF) ---------------------------------------------------

resource "aws_wafv2_web_acl" "web" {
  count       = local.web_enabled && var.web_rate_limit > 0 ? 1 : 0
  name        = "${local.name}-web"
  description = "Per-IP rate limit for the public web frontend"
  scope       = "REGIONAL"

  default_action {
    allow {}
  }

  rule {
    name     = "rate-limit-per-ip"
    priority = 1
    action {
      block {}
    }
    statement {
      rate_based_statement {
        limit                 = var.web_rate_limit
        aggregate_key_type    = "IP"
        evaluation_window_sec = 300
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${local.name}-web-rate-limit"
      sampled_requests_enabled   = true
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "${local.name}-web"
    sampled_requests_enabled   = true
  }
}

resource "aws_wafv2_web_acl_association" "web" {
  count        = local.web_enabled && var.web_rate_limit > 0 ? 1 : 0
  resource_arn = aws_lb.web[0].arn
  web_acl_arn  = aws_wafv2_web_acl.web[0].arn
}

# --- Task and service ------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "web" {
  count             = local.web_enabled ? 1 : 0
  name              = "/${var.project}/${var.environment}/ecs/web"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.logs.arn
}

resource "aws_ecs_task_definition" "web" {
  count                    = local.web_enabled ? 1 : 0
  family                   = "${local.name}-web"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.web_task_size.cpu
  memory                   = var.web_task_size.memory
  execution_role_arn       = aws_iam_role.execution["web"].arn
  task_role_arn            = aws_iam_role.task["web"].arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = local.cpu_architecture
  }

  volume {
    name = "ledger"
    efs_volume_configuration {
      file_system_id     = aws_efs_file_system.web[0].id
      transit_encryption = "ENABLED"
      authorization_config {
        access_point_id = aws_efs_access_point.web[0].id
        iam             = "ENABLED"
      }
    }
  }
  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([
    # Fargate creates the /tmp scratch volume owned by root; this one-shot container makes
    # it usable (sticky, world-writable) before the non-root web process starts. The
    # ledger's EFS access point already belongs to the web user.
    {
      name                   = "volume-init"
      image                  = local.app_image
      essential              = false
      user                   = "0"
      readonlyRootFilesystem = true
      entryPoint             = ["sh", "-c"]
      command                = ["chmod 1777 /tmp"]
      linuxParameters = {
        capabilities = { drop = local.init_drop_capabilities }
      }
      mountPoints = [{ sourceVolume = "tmp", containerPath = "/tmp", readOnly = false }]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.web[0].name
          awslogs-region        = var.region
          awslogs-stream-prefix = "volume-init"
        }
      }
    },
    {
      name                   = "web"
      image                  = local.app_image
      essential              = true
      dependsOn              = [{ containerName = "volume-init", condition = "SUCCESS" }]
      entryPoint             = ["python", "-m", "compiler_optimizer.web"]
      user                   = "10001:10001"
      readonlyRootFilesystem = true
      stopTimeout            = 30
      linuxParameters = {
        initProcessEnabled = true
        capabilities       = { drop = ["ALL"] }
      }
      portMappings = [{ name = "http", containerPort = local.web_port, protocol = "tcp" }]
      environment  = [for name, value in local.web_environment : { name = name, value = value }]
      secrets = [
        { name = "OPTIMIZER_API_TOKEN", valueFrom = aws_secretsmanager_secret.service["optimizer-api-token"].arn },
        { name = "WEB_OPTIMIZER_CA_PEM", valueFrom = local.internal_ca_arn },
        { name = "WEB_CAPABILITY_JSON", valueFrom = aws_ssm_parameter.web_capability[0].arn },
        { name = "WEB_ADMIN_PASSWORD", valueFrom = aws_secretsmanager_secret.service["web-admin-password"].arn },
        { name = "AGENT_API_TOKEN", valueFrom = aws_secretsmanager_secret.service["agent-api-token"].arn },
        { name = "AGENT_CA_PEM", valueFrom = local.internal_ca_arn },
      ]
      mountPoints = [
        { sourceVolume = "ledger", containerPath = local.web_state, readOnly = false },
        { sourceVolume = "tmp", containerPath = "/tmp", readOnly = false },
      ]
      healthCheck = {
        command = [
          "CMD", "python", "-c",
          "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${local.web_port}/healthz', timeout=4)",
        ]
        interval    = 15
        timeout     = 5
        retries     = 3
        startPeriod = 30
      }
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.web[0].name
          awslogs-region        = var.region
          awslogs-stream-prefix = "web"
          mode                  = "non-blocking"
          max-buffer-size       = "4m"
        }
      }
    }
  ])
}

resource "aws_ecs_service" "web" {
  count                  = local.web_enabled ? 1 : 0
  name                   = "web"
  cluster                = aws_ecs_cluster.main.id
  task_definition        = aws_ecs_task_definition.web[0].arn
  desired_count          = local.release_ready ? 1 : 0
  launch_type            = "FARGATE"
  platform_version       = "LATEST"
  propagate_tags         = "SERVICE"
  enable_execute_command = false

  # One SQLite writer: stop the old task before the new one starts (a short outage per
  # deployment). A rollout that never becomes healthy is rolled back by ECS.
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  health_check_grace_period_seconds = 60

  network_configuration {
    subnets          = local.subnet_ids.service
    security_groups  = [aws_security_group.workload["web"].id]
    assign_public_ip = false
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.web[0].arn
    container_name   = "web"
    container_port   = local.web_port
  }

  depends_on = [
    aws_iam_role_policy.execution_secrets,
    aws_iam_role_policy.execution_tls,
    aws_iam_role_policy.execution_web,
    aws_efs_mount_target.web,
    aws_efs_file_system_policy.web,
    aws_lb_listener.web_https,
  ]
}

# --- Alarms --------------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "web" {
  for_each = local.release_ready && local.web_enabled ? {
    unhealthy-targets = { metric = "UnHealthyHostCount", stat = "Maximum", threshold = 0, dimensions = { TargetGroup = aws_lb_target_group.web[0].arn_suffix, LoadBalancer = aws_lb.web[0].arn_suffix } }
    target-5xx        = { metric = "HTTPCode_Target_5XX_Count", stat = "Sum", threshold = 20, dimensions = { LoadBalancer = aws_lb.web[0].arn_suffix } }
  } : {}
  alarm_name          = "${local.alarm_prefix}web-${each.key}"
  alarm_description   = "Web frontend ${each.key} for 10 minutes. Check the web service events in the ECS console and the /${var.project}/${var.environment}/ecs/web log group."
  namespace           = "AWS/ApplicationELB"
  metric_name         = each.value.metric
  dimensions          = each.value.dimensions
  statistic           = each.value.stat
  period              = 300
  evaluation_periods  = 2
  threshold           = each.value.threshold
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}
