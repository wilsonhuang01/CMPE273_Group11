# Isolated CPU worker fleet on EC2 (action U).
#
# Each instance is a trusted host: it runs the worker agent natively under systemd and
# starts every submitted program in a Docker sandbox (no network, seccomp, cgroup limits,
# output caps and the external watchdog, exactly as on a Mac). The bootstrap
# (templates/worker-user-data.sh.tftpl) reads the environment's release pointer, pulls the
# app and compiler images by digest, installs the worker from the wheels inside the app
# image and registers the host's real identity (instance, type, zone, AMI, CPU model).
#
# Isolation from the host: IMDSv2 only, with a hop limit of 1, so containers cannot reach
# instance credentials; sandboxes run with --network none; the worker's API token sits in
# a root-owned file readable only by the worker group; no SSH and no public address.
#
# Scale-in and instance refresh go through a termination lifecycle hook: the host stops
# taking deliveries, finishes its active lease (up to worker_drain_seconds), then lets
# termination continue. Anything it could not finish is fenced and reassigned by the
# coordinator, as after a crash.

locals {
  worker_target   = var.worker_architecture == "arm64" ? "linux-aarch64" : "linux-x86_64"
  worker_asg_name = "${local.name}-workers"
  worker_hooks = {
    launch = "${local.name}-worker-ready"
    drain  = "${local.name}-worker-drain"
  }
  worker_ami_parameter = (
    var.worker_ami_parameter != "" ? var.worker_ami_parameter :
    "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-${var.worker_architecture}"
  )
  evidence_bucket = "${var.project}-evidence-${local.account_id}-${var.region}"
}

data "aws_ssm_parameter" "worker_ami" {
  name = local.worker_ami_parameter
}

resource "aws_cloudwatch_log_group" "workers" {
  name              = "/${var.project}/${var.environment}/workers"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.logs.arn
}

# --- Host identity additions ----------------------------------------------------------

data "aws_iam_policy_document" "worker_host" {
  statement {
    sid     = "ReleaseAndSettings"
    actions = ["ssm:GetParameter"]
    resources = [
      "arn:${local.partition}:ssm:${var.region}:${local.account_id}:parameter/${var.project}/${var.environment}/release",
      aws_ssm_parameter.internal_ca.arn,
    ]
  }
  statement {
    sid = "OwnLifecycle"
    actions = [
      "autoscaling:CompleteLifecycleAction",
      "autoscaling:RecordLifecycleActionHeartbeat",
      "autoscaling:SetInstanceHealth",
    ]
    resources = [
      "arn:${local.partition}:autoscaling:${var.region}:${local.account_id}:autoScalingGroup:*:autoScalingGroupName/${local.worker_asg_name}",
    ]
  }
  statement {
    sid       = "WriteEvaluationEvidence"
    actions   = ["s3:PutObject"]
    resources = ["arn:${local.partition}:s3:::${local.evidence_bucket}/${var.environment}/evaluation/*"]
  }
}

resource "aws_iam_role_policy" "worker_host" {
  name   = "worker-host"
  role   = aws_iam_role.worker.id
  policy = data.aws_iam_policy_document.worker_host.json
}

# --- Launch template ------------------------------------------------------------------------

resource "aws_launch_template" "worker" {
  name_prefix            = "${local.name}-worker-"
  image_id               = data.aws_ssm_parameter.worker_ami.insecure_value
  update_default_version = true
  ebs_optimized          = true

  iam_instance_profile {
    name = aws_iam_instance_profile.worker.name
  }

  network_interfaces {
    associate_public_ip_address = false
    security_groups             = [aws_security_group.workload["worker"].id]
    delete_on_termination       = true
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
    instance_metadata_tags      = "disabled"
  }

  block_device_mappings {
    device_name = "/dev/xvda"
    ebs {
      volume_size           = var.worker_volume_gb
      volume_type           = "gp3"
      encrypted             = true
      delete_on_termination = true
    }
  }

  monitoring {
    enabled = true
  }

  user_data = base64encode(templatefile("${path.module}/templates/worker-user-data.sh.tftpl", {
    region             = var.region
    project            = var.project
    environment        = var.environment
    target             = local.worker_target
    compiler_tag       = var.worker_architecture == "arm64" ? "cmpe273-arm:18" : "cmpe273-clang:18"
    asg_name           = local.worker_asg_name
    launch_hook        = local.worker_hooks.launch
    drain_hook         = local.worker_hooks.drain
    drain_seconds      = var.worker_drain_seconds
    coordinator        = local.coordinator_rpc
    rabbitmq_host      = local.broker_host
    rabbitmq_user      = local.rabbitmq_user
    rabbitmq_secret_id = aws_secretsmanager_secret.service["rabbitmq-password"].arn
    redis_host         = aws_elasticache_replication_group.cache.primary_endpoint_address
    redis_secret_id    = aws_secretsmanager_secret.service["redis-auth-token"].arn
    api_token_secret   = aws_secretsmanager_secret.service["optimizer-api-token"].arn
    log_group          = aws_cloudwatch_log_group.workers.name
    metrics_namespace  = local.metrics_namespace
  }))

  tag_specifications {
    resource_type = "instance"
    tags          = merge(local.tags, { Name = "${local.name}-worker", Role = "sandbox-worker" })
  }
  tag_specifications {
    resource_type = "volume"
    tags          = merge(local.tags, { Name = "${local.name}-worker" })
  }
}

# --- Auto Scaling group --------------------------------------------------------------------

resource "aws_autoscaling_group" "worker" {
  name                      = local.worker_asg_name
  vpc_zone_identifier       = local.subnet_ids.worker
  min_size                  = local.release_ready ? var.worker_capacity.min : 0
  max_size                  = var.worker_capacity.max
  desired_capacity          = local.release_ready ? var.worker_capacity.desired : 0
  health_check_type         = "EC2"
  health_check_grace_period = 900
  # Workers become healthy only after `./project infra up` activates credentials, which
  # happens after the apply; the launch lifecycle hook, not Terraform, gates readiness.
  wait_for_capacity_timeout = "0"
  default_instance_warmup   = 300
  capacity_rebalance        = false
  enabled_metrics = [
    "GroupDesiredCapacity",
    "GroupInServiceInstances",
    "GroupPendingInstances",
    "GroupTerminatingInstances",
  ]

  mixed_instances_policy {
    instances_distribution {
      on_demand_base_capacity                  = 0
      on_demand_percentage_above_base_capacity = 100
    }
    launch_template {
      launch_template_specification {
        launch_template_id = aws_launch_template.worker.id
        version            = aws_launch_template.worker.latest_version
      }
      dynamic "override" {
        for_each = var.worker_instance_types
        content {
          instance_type = override.value
        }
      }
    }
  }

  # A host is InService only after its worker registered and reported ready.
  initial_lifecycle_hook {
    name                 = local.worker_hooks.launch
    lifecycle_transition = "autoscaling:EC2_INSTANCE_LAUNCHING"
    default_result       = "ABANDON"
    heartbeat_timeout    = 1200
  }

  # Scale-in, instance refresh and replacement drain the active lease first.
  initial_lifecycle_hook {
    name                 = local.worker_hooks.drain
    lifecycle_transition = "autoscaling:EC2_INSTANCE_TERMINATING"
    default_result       = "CONTINUE"
    heartbeat_timeout    = var.worker_drain_seconds + 120
  }

  instance_refresh {
    strategy = "Rolling"
    preferences {
      min_healthy_percentage = 100
      max_healthy_percentage = 200
      instance_warmup        = 300
      skip_matching          = false
    }
  }

  tag {
    key                 = "Name"
    value               = "${local.name}-worker"
    propagate_at_launch = false
  }

  dynamic "tag" {
    for_each = local.tags
    content {
      key                 = tag.key
      value               = tag.value
      propagate_at_launch = false
    }
  }

  lifecycle {
    precondition {
      condition     = !local.release_ready || length(local.missing_endpoints) == 0 || var.enable_nat_gateway
      error_message = "Workers need the autoscaling and ssm interface endpoints (or a NAT gateway)."
    }
  }
}
