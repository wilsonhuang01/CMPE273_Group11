# Prometheus and Grafana on AWS: the local observability stack (compose.yaml, monitoring/)
# for a deployed environment. One Fargate task runs both, plus a one-shot config-init
# container that writes their configuration (monitoring/aws/prepare.py).
#
# - Prometheus scrapes every service's /metrics on the health port, found through the
#   Cloud Map namespace (ECS services) and the EC2 API (worker Auto Scaling group). Its
#   time series live on the task's ephemeral storage, so a replaced task starts empty;
#   CloudWatch keeps the long-term metrics and alarms (monitoring.tf).
# - Grafana provisions the local dashboard and alert rules, with a CloudWatch data source
#   for Amazon MQ queue depth (Amazon MQ has no Prometheus endpoint) and for logs.
# - Both are reached through the web load balancer on their own host names, only from
#   monitoring_allowed_cidrs (default: api_allowed_cidrs). Grafana also requires its admin
#   login; the password is the environment's grafana-admin-password secret.
# - The upstream images are copied into ECR by `./project release mirror-monitoring`,
#   because the private subnets have no route to Docker Hub.

locals {
  monitoring_enabled = var.enable_monitoring_ui && local.web_enabled && local.web_zone
  monitoring_cidrs   = length(var.monitoring_allowed_cidrs) > 0 ? var.monitoring_allowed_cidrs : var.api_allowed_cidrs
  monitoring_hosts = {
    grafana    = { host = "grafana.${var.web_domain_name}", port = 3000, health = "/api/health" }
    prometheus = { host = "prometheus.${var.web_domain_name}", port = 9090, health = "/-/healthy" }
  }
  monitoring_registry = "${local.account_id}.dkr.ecr.${var.region}.amazonaws.com"
  monitoring_images = local.monitoring_enabled ? {
    for name, tag in var.monitoring_images :
    name => "${local.monitoring_registry}/${var.project}/${name}@${data.aws_ecr_image.monitoring[name].image_digest}"
  } : {}
  monitoring_agent_names = sort([for key, service in local.control_services : service.role if service.workload == "agents"])
}

data "aws_ecr_image" "monitoring" {
  for_each        = var.enable_monitoring_ui ? var.monitoring_images : {}
  repository_name = "${var.project}/${each.key}"
  image_tag       = each.value
}

# --- Permissions ---------------------------------------------------------------------------

data "aws_iam_policy_document" "monitoring" {
  statement {
    sid = "DiscoverWorkers"
    actions = [
      "ec2:DescribeInstances",
      "ec2:DescribeAvailabilityZones",
      "ec2:DescribeRegions",
    ]
    resources = ["*"]
  }
  statement {
    sid = "ReadMetrics"
    actions = [
      "cloudwatch:GetMetricData",
      "cloudwatch:GetMetricStatistics",
      "cloudwatch:ListMetrics",
      "cloudwatch:DescribeAlarms",
      "cloudwatch:DescribeAlarmsForMetric",
      "cloudwatch:DescribeAlarmHistory",
      "tag:GetResources",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "ListLogGroups"
    actions   = ["logs:DescribeLogGroups", "logs:GetQueryResults", "logs:StopQuery"]
    resources = ["*"]
  }
  statement {
    sid     = "QueryProjectLogs"
    actions = ["logs:StartQuery", "logs:GetLogEvents", "logs:FilterLogEvents", "logs:GetLogGroupFields"]
    resources = [
      "arn:${local.partition}:logs:${var.region}:${local.account_id}:log-group:/${var.project}/${var.environment}/*",
    ]
  }
}

resource "aws_iam_role_policy" "monitoring" {
  count  = local.monitoring_enabled ? 1 : 0
  name   = "read-metrics-and-discover-workers"
  role   = aws_iam_role.task["monitoring"].id
  policy = data.aws_iam_policy_document.monitoring.json
}

# --- Network ---------------------------------------------------------------------------------

resource "aws_vpc_security_group_ingress_rule" "monitoring_from_lb" {
  for_each                     = local.monitoring_enabled ? local.monitoring_hosts : {}
  security_group_id            = aws_security_group.workload["monitoring"].id
  referenced_security_group_id = aws_security_group.web_lb[0].id
  ip_protocol                  = "tcp"
  from_port                    = each.value.port
  to_port                      = each.value.port
  description                  = "${each.key}-from-load-balancer"
}

resource "aws_vpc_security_group_egress_rule" "web_lb_monitoring" {
  for_each                     = local.monitoring_enabled ? local.monitoring_hosts : {}
  security_group_id            = aws_security_group.web_lb[0].id
  referenced_security_group_id = aws_security_group.workload["monitoring"].id
  ip_protocol                  = "tcp"
  from_port                    = each.value.port
  to_port                      = each.value.port
  description                  = "HTTP to ${each.key}"
}

# --- Load balancer: host names restricted to the operator's networks ---------------------------

resource "aws_acm_certificate" "monitoring" {
  count                     = local.monitoring_enabled ? 1 : 0
  domain_name               = local.monitoring_hosts.grafana.host
  subject_alternative_names = [local.monitoring_hosts.prometheus.host]
  validation_method         = "DNS"
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "monitoring_validation" {
  for_each = local.monitoring_enabled ? {
    for option in aws_acm_certificate.monitoring[0].domain_validation_options : option.domain_name => option
  } : {}
  zone_id         = var.web_hosted_zone_id
  name            = each.value.resource_record_name
  type            = each.value.resource_record_type
  records         = [each.value.resource_record_value]
  ttl             = 300
  allow_overwrite = true
}

resource "aws_acm_certificate_validation" "monitoring" {
  count                   = local.monitoring_enabled ? 1 : 0
  certificate_arn         = aws_acm_certificate.monitoring[0].arn
  validation_record_fqdns = [for record in aws_route53_record.monitoring_validation : record.fqdn]
}

resource "aws_lb_listener_certificate" "monitoring" {
  count           = local.monitoring_enabled ? 1 : 0
  listener_arn    = aws_lb_listener.web_https[0].arn
  certificate_arn = aws_acm_certificate_validation.monitoring[0].certificate_arn
}

resource "aws_lb_target_group" "monitoring" {
  for_each             = local.monitoring_enabled ? local.monitoring_hosts : {}
  name                 = substr("${local.name}-${each.key}", 0, 32)
  port                 = each.value.port
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = aws_vpc.main.id
  deregistration_delay = 15
  health_check {
    enabled             = true
    protocol            = "HTTP"
    path                = each.value.health
    matcher             = "200"
    interval            = 15
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_listener_rule" "monitoring" {
  for_each     = local.monitoring_enabled ? local.monitoring_hosts : {}
  listener_arn = aws_lb_listener.web_https[0].arn
  priority     = each.key == "grafana" ? 10 : 11
  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.monitoring[each.key].arn
  }
  condition {
    host_header {
      values = [each.value.host]
    }
  }
  condition {
    source_ip {
      values = local.monitoring_cidrs
    }
  }
}

# Everyone else asking for these host names gets 403, not the public web frontend.
resource "aws_lb_listener_rule" "monitoring_refused" {
  count        = local.monitoring_enabled ? 1 : 0
  listener_arn = aws_lb_listener.web_https[0].arn
  priority     = 20
  action {
    type = "fixed-response"
    fixed_response {
      content_type = "text/plain"
      message_body = "Monitoring is available only from the operator's networks."
      status_code  = "403"
    }
  }
  condition {
    host_header {
      values = [for host in local.monitoring_hosts : host.host]
    }
  }
}

resource "aws_route53_record" "monitoring" {
  for_each = local.monitoring_enabled ? local.monitoring_hosts : {}
  zone_id  = var.web_hosted_zone_id
  name     = each.value.host
  type     = "A"
  alias {
    name                   = aws_lb.web[0].dns_name
    zone_id                = aws_lb.web[0].zone_id
    evaluate_target_health = true
  }
}

# --- Task and service ------------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "monitoring" {
  count             = local.monitoring_enabled ? 1 : 0
  name              = "/${var.project}/${var.environment}/ecs/monitoring"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.logs.arn
}

locals {
  monitoring_log = {
    for container in ["config-init", "prometheus", "grafana"] : container => {
      logDriver = "awslogs"
      options = {
        awslogs-group         = local.monitoring_enabled ? aws_cloudwatch_log_group.monitoring[0].name : ""
        awslogs-region        = var.region
        awslogs-stream-prefix = container
      }
    }
  }
  monitoring_config_environment = {
    AWS_REGION          = var.region
    DISCOVERY_NAMESPACE = local.namespace
    SCRAPE_SERVICES     = "coordinator,scheduler"
    SCRAPE_AGENTS       = join(",", local.monitoring_agent_names)
    WORKER_GROUP        = local.worker_asg_name
    BROKER_NAME         = aws_mq_broker.main.broker_name
    PROMETHEUS_RULES    = file("${path.module}/../../../monitoring/prometheus/alerts.yml")
    GRAFANA_DASHBOARD   = file("${path.module}/../../../monitoring/grafana/dashboards/optimizer.json")
    MONITORING_PREPARE  = file("${path.module}/../../../monitoring/aws/prepare.py")
  }
}

resource "aws_ecs_task_definition" "monitoring" {
  count                    = local.monitoring_enabled ? 1 : 0
  family                   = "${local.name}-monitoring"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.monitoring_task_size.cpu
  memory                   = var.monitoring_task_size.memory
  execution_role_arn       = aws_iam_role.execution["monitoring"].arn
  task_role_arn            = aws_iam_role.task["monitoring"].arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = local.cpu_architecture
  }

  volume { name = "config" }
  volume { name = "prometheus-data" }
  volume { name = "grafana-data" }
  volume { name = "grafana-tmp" }

  container_definitions = jsonencode([
    {
      # Writes /config and hands the data volumes to the images' non-root users.
      name                   = "config-init"
      image                  = local.app_image
      essential              = false
      user                   = "0"
      readonlyRootFilesystem = true
      entryPoint             = ["python", "-c"]
      command                = ["import os; exec(compile(os.environ['MONITORING_PREPARE'], 'prepare.py', 'exec'), {'__name__': '__main__'})"]
      environment            = [for name, value in local.monitoring_config_environment : { name = name, value = value }]
      linuxParameters = {
        capabilities = { drop = local.init_drop_capabilities }
      }
      mountPoints = [
        { sourceVolume = "config", containerPath = "/config", readOnly = false },
        { sourceVolume = "prometheus-data", containerPath = "/prometheus", readOnly = false },
        { sourceVolume = "grafana-data", containerPath = "/var/lib/grafana", readOnly = false },
        { sourceVolume = "grafana-tmp", containerPath = "/grafana-tmp", readOnly = false },
      ]
      logConfiguration = local.monitoring_log["config-init"]
    },
    {
      name                   = "prometheus"
      image                  = lookup(local.monitoring_images, "prometheus", "")
      essential              = true
      dependsOn              = [{ containerName = "config-init", condition = "SUCCESS" }]
      user                   = "65534:65534"
      readonlyRootFilesystem = true
      command = [
        "--config.file=/config/prometheus/prometheus.yml",
        "--storage.tsdb.path=/prometheus",
        "--storage.tsdb.retention.time=${var.monitoring_retention}",
        "--web.listen-address=:9090",
        "--web.external-url=https://${local.monitoring_hosts.prometheus.host}",
      ]
      linuxParameters = {
        initProcessEnabled = true
        capabilities       = { drop = ["ALL"] }
      }
      portMappings = [{ name = "prometheus", containerPort = 9090, protocol = "tcp" }]
      mountPoints = [
        { sourceVolume = "config", containerPath = "/config", readOnly = true },
        { sourceVolume = "prometheus-data", containerPath = "/prometheus", readOnly = false },
      ]
      healthCheck = {
        command     = ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:9090/-/healthy"]
        interval    = 15
        timeout     = 5
        retries     = 3
        startPeriod = 30
      }
      logConfiguration = local.monitoring_log["prometheus"]
    },
    {
      name                   = "grafana"
      image                  = lookup(local.monitoring_images, "grafana", "")
      essential              = true
      dependsOn              = [{ containerName = "config-init", condition = "SUCCESS" }]
      user                   = "472:0"
      readonlyRootFilesystem = true
      environment = [for name, value in {
        AWS_REGION                            = var.region
        GF_PATHS_PROVISIONING                 = "/config/grafana/provisioning"
        GF_PATHS_PLUGINS                      = "/usr/share/grafana/plugins-offline"
        GF_SERVER_ROOT_URL                    = "https://${local.monitoring_hosts.grafana.host}"
        GF_SECURITY_ADMIN_USER                = "admin"
        GF_SECURITY_COOKIE_SECURE             = "true"
        GF_SECURITY_DISABLE_GRAVATAR          = "true"
        GF_USERS_ALLOW_SIGN_UP                = "false"
        GF_AUTH_ANONYMOUS_ENABLED             = "false"
        GF_ANALYTICS_REPORTING_ENABLED        = "false"
        GF_ANALYTICS_CHECK_FOR_UPDATES        = "false"
        GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES = "false"
        GF_NEWS_NEWS_FEED_ENABLED             = "false"
        # No internet route: never try to download plugins at start.
        GF_PLUGINS_PREINSTALL_DISABLED            = "true"
        GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH = "/config/grafana/dashboards/optimizer.json"
      } : { name = name, value = value }]
      secrets = [
        { name = "GF_SECURITY_ADMIN_PASSWORD", valueFrom = aws_secretsmanager_secret.service["grafana-admin-password"].arn },
      ]
      linuxParameters = {
        initProcessEnabled = true
        capabilities       = { drop = ["ALL"] }
      }
      portMappings = [{ name = "grafana", containerPort = 3000, protocol = "tcp" }]
      mountPoints = [
        { sourceVolume = "config", containerPath = "/config", readOnly = true },
        { sourceVolume = "grafana-data", containerPath = "/var/lib/grafana", readOnly = false },
        { sourceVolume = "grafana-tmp", containerPath = "/tmp", readOnly = false },
      ]
      healthCheck = {
        command     = ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:3000/api/health"]
        interval    = 15
        timeout     = 5
        retries     = 3
        startPeriod = 60
      }
      logConfiguration = local.monitoring_log["grafana"]
    },
  ])
}

resource "aws_ecs_service" "monitoring" {
  count                  = local.monitoring_enabled ? 1 : 0
  name                   = "monitoring"
  cluster                = aws_ecs_cluster.main.id
  task_definition        = aws_ecs_task_definition.monitoring[0].arn
  desired_count          = local.release_ready ? 1 : 0
  launch_type            = "FARGATE"
  platform_version       = "LATEST"
  propagate_tags         = "SERVICE"
  enable_execute_command = false

  # Prometheus data is per task, so never run two side by side.
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 100
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  health_check_grace_period_seconds = 120

  network_configuration {
    subnets          = local.subnet_ids.service
    security_groups  = [aws_security_group.workload["monitoring"].id]
    assign_public_ip = false
  }

  dynamic "load_balancer" {
    for_each = local.monitoring_hosts
    content {
      target_group_arn = aws_lb_target_group.monitoring[load_balancer.key].arn
      container_name   = load_balancer.key
      container_port   = load_balancer.value.port
    }
  }

  depends_on = [
    aws_iam_role_policy.execution_secrets,
    aws_iam_role_policy.monitoring,
    aws_lb_listener_rule.monitoring,
  ]
}
