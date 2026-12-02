# Monitoring, alarms and log controls (action V).
#
# Every service writes one JSON object per log line. Each service also writes a CloudWatch
# Embedded Metric Format record every minute (compiler_optimizer.monitoring.cloudwatch),
# built from the same Prometheus collectors that the local Grafana dashboards read. So
# CloudWatch gets the metrics without an agent, scraper or extra permissions. Counters are
# sent as per-minute deltas, gauges as values. Every record carries [Environment(, label)];
# readiness and dependency records also carry [Environment, Service(, label)].
#
# Alarms notify the SNS topic, which emails alarm_emails (set in git-ignored local tfvars).
# The environment's budget notifications go to the same topic. Service alarms exist only
# once a release is deployed, so an empty environment does not page anyone.

locals {
  metrics_namespace = "CMPE273/Optimizer"
  log_namespace     = "CMPE273/Optimizer/Logs"
  alarm_prefix      = "${local.name}-"
  env_dimension     = { Environment = var.environment }
  alarm_actions     = [aws_sns_topic.alarms.arn]
  monitored_groups = merge(
    { for key, group in aws_cloudwatch_log_group.service : key => group.name },
    { workers = aws_cloudwatch_log_group.workers.name },
  )
  coordinator_dependencies = ["rabbitmq", "redis", "storage", "agents"]
}

# --- Notification topic -------------------------------------------------------------------

data "aws_iam_policy_document" "alarms_key" {
  source_policy_documents = [data.aws_iam_policy_document.key_admin.json]
  statement {
    sid       = "AlarmPublishers"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey*"]
    resources = ["*"]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com", "budgets.amazonaws.com"]
    }
  }
}

resource "aws_kms_key" "alarms" {
  description             = "${local.name} alarm notifications"
  enable_key_rotation     = true
  deletion_window_in_days = local.kms_deletion_window
  policy                  = data.aws_iam_policy_document.alarms_key.json
}

resource "aws_kms_alias" "alarms" {
  name          = "alias/${local.name}/alarms"
  target_key_id = aws_kms_key.alarms.key_id
}

resource "aws_sns_topic" "alarms" {
  name              = "${local.name}-alarms"
  kms_master_key_id = aws_kms_key.alarms.arn
}

data "aws_iam_policy_document" "alarms_topic" {
  statement {
    sid       = "CloudWatchAlarms"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alarms.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
  statement {
    sid       = "Budgets"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alarms.arn]
    principals {
      type        = "Service"
      identifiers = ["budgets.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "alarms" {
  arn    = aws_sns_topic.alarms.arn
  policy = data.aws_iam_policy_document.alarms_topic.json
}

resource "aws_sns_topic_subscription" "alarm_email" {
  for_each  = toset(var.alarm_emails)
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = each.value
}

# --- Log redaction and error counting ---------------------------------------------------------

resource "aws_cloudwatch_log_data_protection_policy" "redact" {
  for_each       = local.monitored_groups
  log_group_name = each.value
  policy_document = jsonencode({
    Name    = "redact-credentials"
    Version = "2021-06-01"
    Statement = [
      {
        Sid            = "audit"
        DataIdentifier = local.redacted_identifiers
        Operation      = { Audit = { FindingsDestination = {} } }
      },
      {
        Sid            = "redact"
        DataIdentifier = local.redacted_identifiers
        Operation      = { Deidentify = { MaskConfig = {} } }
      },
    ]
  })
}

locals {
  # Services never log credentials; this masks one that slips through anyway.
  redacted_identifiers = [
    for id in ["AwsSecretKey", "OpenSshPrivateKey", "PgpPrivateKey", "PkcsPrivateKey", "PuttyPrivateKey"] :
    "arn:${local.partition}:dataprotection::aws:data-identifier/${id}"
  ]
}

resource "aws_cloudwatch_log_metric_filter" "errors" {
  for_each       = local.monitored_groups
  name           = "${local.name}-${each.key}-errors"
  log_group_name = each.value
  # Unhandled exceptions and failed sandbox/infrastructure operations.
  pattern = "?Traceback ?\"sandbox operation failed\" ?\"worker delivery interrupted\""
  metric_transformation {
    name          = "Errors-${var.environment}"
    namespace     = local.log_namespace
    value         = "1"
    default_value = "0"
  }
}

# --- Alarms --------------------------------------------------------------------------------------

locals {
  # name => {metric, dimensions, statistic, comparison, threshold, periods, period, missing, description}
  metric_alarms = merge(
    {
      queue-age = {
        metric      = "OldestActiveTaskSeconds", dimensions = local.env_dimension, statistic = "Maximum"
        comparison  = "GreaterThanThreshold", threshold = var.alarm_thresholds.oldest_task_seconds
        periods     = 3, period = 300, missing = "notBreaching"
        description = "The oldest accepted or running task is older than the threshold: dispatch or workers are not keeping up. Check FleetWorkers and the coordinator log."
      }
      dispatcher-liveness = {
        metric      = "DispatcherAlive", dimensions = local.env_dimension, statistic = "Maximum"
        comparison  = "LessThanThreshold", threshold = 1, periods = 3, period = 60, missing = "breaching"
        description = "No coordinator reports a live submission dispatcher. Check the coordinator service events and its log group."
      }
      stale-leases = {
        metric      = "StaleAssignedWorkers", dimensions = local.env_dimension, statistic = "Maximum"
        comparison  = "GreaterThanThreshold", threshold = 0, periods = 3, period = 300, missing = "notBreaching"
        description = "Work is assigned to workers whose heartbeats stopped; leases will expire and be reassigned. Check the worker Auto Scaling group."
      }
      expired-leases = {
        metric      = "Retries", dimensions = merge(local.env_dimension, { reason = "lease_expired" }), statistic = "Maximum"
        comparison  = "GreaterThanThreshold", threshold = 0, periods = 1, period = 300, missing = "notBreaching"
        description = "An execution lease expired and the attempt was retried. Expected during fault drills; otherwise check worker health."
      }
      worker-heartbeat = {
        metric      = "WorkerHeartbeatMaxAgeSeconds", dimensions = local.env_dimension, statistic = "Maximum"
        comparison  = "GreaterThanThreshold", threshold = var.alarm_thresholds.worker_heartbeat_seconds
        periods     = 3, period = 60, missing = "notBreaching"
        description = "A registered worker has not sent a heartbeat recently."
      }
      sandbox-cleanup = {
        metric      = "FleetJobs", dimensions = merge(local.env_dimension, { state = "cleanup" }), statistic = "Maximum"
        comparison  = "GreaterThanThreshold", threshold = 0, periods = 3, period = 300, missing = "notBreaching"
        description = "Sandbox cleanup has not been confirmed for 15 minutes. The host may hold a stuck container; replace it with ./project ops replace-worker."
      }
      unconfirmed-cleanup = {
        metric      = "RecoveryTerminal", dimensions = merge(local.env_dimension, { reason = "sandbox_cleanup_unconfirmed" }), statistic = "Maximum"
        comparison  = "GreaterThanThreshold", threshold = 0, periods = 1, period = 300, missing = "notBreaching"
        description = "A task ended because sandbox cleanup could not be confirmed."
      }
      outbox-stuck = {
        metric      = "RecoveryOutboxPending", dimensions = local.env_dimension, statistic = "Minimum"
        comparison  = "GreaterThanThreshold", threshold = 0, periods = 3, period = 300, missing = "notBreaching"
        description = "Recovery publications to RabbitMQ/Redis stay unconfirmed: a broker or cache outage."
      }
      model-calls = {
        metric      = "ModelCalls", dimensions = local.env_dimension, statistic = "Sum"
        comparison  = "GreaterThanThreshold", threshold = var.alarm_thresholds.model_calls_per_hour
        periods     = 1, period = 3600, missing = "notBreaching"
        description = "Model provider calls in the last hour exceed the budgeted rate."
      }
      model-tokens = {
        metric      = "ModelTokens", dimensions = local.env_dimension, statistic = "Sum"
        comparison  = "GreaterThanThreshold", threshold = var.alarm_thresholds.model_tokens_per_hour
        periods     = 1, period = 3600, missing = "notBreaching"
        description = "Model tokens in the last hour exceed the budgeted rate (cost)."
      }
    },
    {
      for dependency in local.coordinator_dependencies : "dependency-${dependency}" => {
        metric      = "DependencyUp"
        dimensions  = merge(local.env_dimension, { Service = "coordinator", dependency = dependency })
        statistic   = "Maximum", comparison = "LessThanThreshold", threshold = 1
        periods     = 3, period = 60, missing = "notBreaching"
        description = "No coordinator can reach ${dependency}. Run ./project infra validate --env ${var.environment} for the managed services."
      }
    },
  )
}

resource "aws_cloudwatch_metric_alarm" "service" {
  for_each            = local.release_ready ? local.metric_alarms : {}
  alarm_name          = "${local.alarm_prefix}${each.key}"
  alarm_description   = each.value.description
  namespace           = local.metrics_namespace
  metric_name         = each.value.metric
  dimensions          = each.value.dimensions
  statistic           = each.value.statistic
  comparison_operator = each.value.comparison
  threshold           = each.value.threshold
  evaluation_periods  = each.value.periods
  period              = each.value.period
  treat_missing_data  = each.value.missing
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "errors" {
  count               = local.release_ready ? 1 : 0
  alarm_name          = "${local.alarm_prefix}errors"
  alarm_description   = "Unhandled exceptions or failed sandbox operations in service or worker logs. Run ./project ops trace for an affected task, or open Logs Insights on the error lines."
  namespace           = local.log_namespace
  metric_name         = "Errors-${var.environment}"
  statistic           = "Sum"
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.alarm_thresholds.errors_per_5_minutes
  evaluation_periods  = 1
  period              = 300
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
}

# Hosts in service whose worker is not registered and fresh.
resource "aws_cloudwatch_metric_alarm" "worker_capacity" {
  count               = local.release_ready ? 1 : 0
  alarm_name          = "${local.alarm_prefix}worker-capacity"
  alarm_description   = "Fewer fresh registered workers than in-service EC2 hosts for 15 minutes. Check the worker log group (bootstrap stream) and replace the host."
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  evaluation_periods  = 3
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions

  metric_query {
    id          = "missing"
    expression  = "hosts - (idle + busy)"
    label       = "Hosts without a fresh worker"
    return_data = true
  }
  metric_query {
    id = "hosts"
    metric {
      namespace   = "AWS/AutoScaling"
      metric_name = "GroupInServiceInstances"
      dimensions  = { AutoScalingGroupName = aws_autoscaling_group.worker.name }
      stat        = "Minimum"
      period      = 300
    }
  }
  dynamic "metric_query" {
    for_each = toset(["idle", "busy"])
    content {
      id = metric_query.value
      metric {
        namespace   = local.metrics_namespace
        metric_name = "FleetWorkers"
        dimensions  = merge(local.env_dimension, { state = metric_query.value })
        stat        = "Maximum"
        period      = 300
      }
    }
  }
}

# ECS services running fewer tasks than desired (Container Insights).
resource "aws_cloudwatch_metric_alarm" "service_tasks" {
  for_each            = local.release_ready ? local.control_services : {}
  alarm_name          = "${local.alarm_prefix}tasks-${each.key}"
  alarm_description   = "${each.key} runs fewer tasks than desired for 10 minutes. Check the service events in the ECS console and the ${each.key} log group."
  comparison_operator = "LessThanThreshold"
  threshold           = 0
  evaluation_periods  = 2
  treat_missing_data  = "breaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions

  metric_query {
    id          = "gap"
    expression  = "running - desired"
    return_data = true
  }
  dynamic "metric_query" {
    for_each = { running = "RunningTaskCount", desired = "DesiredTaskCount" }
    content {
      id = metric_query.key
      metric {
        namespace   = "ECS/ContainerInsights"
        metric_name = metric_query.value
        dimensions  = { ClusterName = aws_ecs_cluster.main.name, ServiceName = each.key }
        stat        = "Average"
        period      = 300
      }
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "api" {
  for_each = local.release_ready && local.api_enabled ? {
    unhealthy-targets = { metric = "UnHealthyHostCount", stat = "Maximum", threshold = 0, dimensions = { TargetGroup = aws_lb_target_group.api[0].arn_suffix, LoadBalancer = aws_lb.api[0].arn_suffix } }
    load-balancer-5xx = { metric = "HTTPCode_ELB_5XX_Count", stat = "Sum", threshold = 10, dimensions = { LoadBalancer = aws_lb.api[0].arn_suffix } }
  } : {}
  alarm_name          = "${local.alarm_prefix}api-${each.key}"
  alarm_description   = "Client endpoint ${each.key}. Coordinator tasks are failing their gRPC health check, or the load balancer cannot reach them."
  namespace           = "AWS/ApplicationELB"
  metric_name         = each.value.metric
  dimensions          = each.value.dimensions
  statistic           = each.value.stat
  comparison_operator = "GreaterThanThreshold"
  threshold           = each.value.threshold
  evaluation_periods  = 3
  period              = 60
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

resource "aws_cloudwatch_metric_alarm" "database" {
  for_each = {
    storage = { metric = "FreeStorageSpace", comparison = "LessThanThreshold", threshold = 2 * 1024 * 1024 * 1024, stat = "Minimum" }
    cpu     = { metric = "CPUUtilization", comparison = "GreaterThanThreshold", threshold = 85, stat = "Average" }
  }
  alarm_name          = "${local.alarm_prefix}database-${each.key}"
  alarm_description   = "RDS ${each.value.metric} on ${aws_db_instance.state.identifier}."
  namespace           = "AWS/RDS"
  metric_name         = each.value.metric
  dimensions          = { DBInstanceIdentifier = aws_db_instance.state.identifier }
  statistic           = each.value.stat
  comparison_operator = each.value.comparison
  threshold           = each.value.threshold
  evaluation_periods  = 3
  period              = 300
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.alarm_actions
  ok_actions          = local.alarm_actions
}

# --- Dashboard -----------------------------------------------------------------------------------
# The CloudWatch counterpart of monitoring/grafana/dashboards: the same collectors, read
# from EMF instead of a Prometheus scrape.

locals {
  ns = local.metrics_namespace
  dashboard_widgets = [
    { title = "Tasks by state", metrics = [for s in ["accepted", "running", "completed", "failed"] : [local.ns, "Tasks", "Environment", var.environment, "status", s, { stat = "Maximum" }]] },
    { title = "Oldest active task (s)", metrics = [[local.ns, "OldestActiveTaskSeconds", "Environment", var.environment, { stat = "Maximum" }]] },
    { title = "Fleet workers", metrics = [for s in ["idle", "busy", "stale"] : [local.ns, "FleetWorkers", "Environment", var.environment, "state", s, { stat = "Maximum" }]] },
    { title = "Fleet jobs", metrics = [for s in ["pending", "assigned", "running", "cleanup", "completed", "failed"] : [local.ns, "FleetJobs", "Environment", var.environment, "state", s, { stat = "Maximum" }]] },
    { title = "Coordinator dependencies (1 = up)", metrics = [for d in local.coordinator_dependencies : [local.ns, "DependencyUp", "Environment", var.environment, "Service", "coordinator", "dependency", d, { stat = "Minimum" }]] },
    { title = "Dispatcher alive / worker heartbeat age", metrics = [[local.ns, "DispatcherAlive", "Environment", var.environment, { stat = "Maximum" }], [local.ns, "WorkerHeartbeatMaxAgeSeconds", "Environment", var.environment, { stat = "Maximum", yAxis = "right" }]] },
    { title = "Retries by reason (per minute)", metrics = [for r in ["infrastructure_failure", "program_crash", "lease_expired", "no_healthy_worker", "other"] : [local.ns, "Retries", "Environment", var.environment, "reason", r, { stat = "Maximum" }]] },
    { title = "Model calls and tokens (per minute)", metrics = [[local.ns, "ModelCalls", "Environment", var.environment, { stat = "Sum" }], [local.ns, "ModelTokens", "Environment", var.environment, "direction", "input", { stat = "Sum", yAxis = "right" }], [local.ns, "ModelTokens", "Environment", var.environment, "direction", "output", { stat = "Sum", yAxis = "right" }]] },
    { title = "Errors in logs", metrics = [[local.log_namespace, "Errors-${var.environment}", { stat = "Sum" }]] },
    { title = "Worker hosts", metrics = [for m in ["GroupDesiredCapacity", "GroupInServiceInstances", "GroupTerminatingInstances"] : ["AWS/AutoScaling", m, "AutoScalingGroupName", local.worker_asg_name, { stat = "Maximum" }]] },
    { title = "ECS CPU utilization", metrics = [for k in keys(local.control_services) : ["AWS/ECS", "CPUUtilization", "ClusterName", local.name, "ServiceName", k, { stat = "Average" }]] },
    { title = "Database", metrics = [["AWS/RDS", "CPUUtilization", "DBInstanceIdentifier", "${local.name}-state"], ["AWS/RDS", "DatabaseConnections", "DBInstanceIdentifier", "${local.name}-state", { yAxis = "right" }]] },
  ]
}

resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = local.name
  dashboard_body = jsonencode({
    widgets = concat(
      [
        for index, widget in local.dashboard_widgets : {
          type   = "metric"
          x      = (index % 2) * 12
          y      = floor(index / 2) * 6
          width  = 12
          height = 6
          properties = {
            title   = widget.title
            region  = var.region
            view    = "timeSeries"
            stacked = false
            period  = 60
            metrics = widget.metrics
          }
        }
      ],
      [
        {
          type   = "log"
          x      = 0
          y      = ceil(length(local.dashboard_widgets) / 2) * 6
          width  = 24
          height = 8
          properties = {
            title  = "Task lifecycle events"
            region = var.region
            query  = "SOURCE '${aws_cloudwatch_log_group.service["coordinator"].name}' | filter ispresent(task_id) | fields @timestamp, event, task_id, status, reason, worker_id | sort @timestamp desc | limit 100"
            view   = "table"
          }
        }
      ],
    )
  })
}
