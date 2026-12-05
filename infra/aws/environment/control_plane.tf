# Control plane on ECS/Fargate (action T).
#
# The coordinator, scheduler and the six agent roles run as Fargate services in the
# private service subnets. None of them has a Docker socket or runs submitted code:
# sandboxes run only on the EC2 workers (workers.tf). Services find each other through a
# private Cloud Map namespace and talk gRPC over TLS. Certificates come from an internal
# CA that `./project infra up` issues in memory; its private key is discarded afterwards
# (see tools/infra.py issue_internal_tls).
#
# Images are the digests of the release promoted to this environment. Until a release
# exists every service has desired_count 0. `./project release deploy` rolls services to a
# newly promoted release; a later `infra up` passes the same digests, so Terraform and the
# release pointer never disagree.

locals {
  namespace = "${var.environment}.${var.project}.internal"
  # Must equal compiler_optimizer.shared.agents_rpc.AGENT_NAMES (tests/test_cloud_deployment.py).
  agent_roles     = ["performance", "memory", "architecture", "correctness", "critic", "benchmark"]
  coordinator_dns = "coordinator.${local.namespace}"
  coordinator_rpc = "${local.coordinator_dns}:${local.ports.grpc}"

  unreleased_image = "${local.account_id}.dkr.ecr.${var.region}.amazonaws.com/${var.project}/app:unreleased"
  app_image        = local.release_ready ? var.release_images.app : local.unreleased_image

  control_services = merge(
    {
      coordinator = {
        role     = "coordinator"
        workload = "coordinator"
        user     = "10001:10001"
        state    = "/var/lib/compiler-optimizer"
        count    = var.service_capacity.coordinator_tasks
        size     = var.task_size.coordinator
        discover = true
      }
      scheduler = {
        role     = "scheduler"
        workload = "scheduler"
        user     = "10001:10001"
        state    = "/var/lib/compiler-optimizer"
        count    = var.service_capacity.scheduler_tasks
        size     = var.task_size.scheduler
        # Registered for Prometheus (observability.tf); nothing connects to it otherwise.
        discover = true
      }
    },
    {
      for role in local.agent_roles : "agent-${role}" => {
        role     = role
        workload = "agents"
        user     = "10002:10002"
        state    = "/var/lib/compiler-agent"
        count    = var.service_capacity.agent_tasks
        size     = var.task_size.agent
        discover = true
      }
    },
  )

  agent_endpoints = jsonencode({
    for role in local.agent_roles : role => "${role}.${local.namespace}:${local.ports.grpc}"
  })

  common_environment = {
    AWS_REGION             = var.region
    HEALTH_HOST            = "0.0.0.0"
    HEALTH_PORT            = tostring(local.ports.health)
    TLS_MATERIAL_DIRECTORY = "/tmp/tls"
    CLOUDWATCH_METRICS     = "emf"
    METRICS_ENVIRONMENT    = var.environment
    METRICS_NAMESPACE      = local.metrics_namespace
  }

  service_environment = {
    coordinator = merge(local.common_environment, local.coordinator_environment, {
      GRPC_HOST         = "0.0.0.0"
      GRPC_PORT         = tostring(local.ports.grpc)
      STATE_DIRECTORY   = "/var/lib/compiler-optimizer"
      EXECUTION_ENABLED = "true"
      TRANSFER_ENABLED  = "true"
      FLEET_ENABLED     = "true"
      EXECUTION_BACKEND = "remote"
      AGENT_BACKEND     = "rpc"
      AGENT_TLS         = "true"
      AGENT_ENDPOINTS   = local.agent_endpoints
      # Whole agent call budget. Model calls take far longer than the 15 s default:
      # 110 s fits a 60 s model call plus a repair, under the 120 s maximum.
      AGENT_TIMEOUT_SECONDS = var.enable_bedrock ? "110" : "15"
      METRICS_SERVICE       = "coordinator"
      METRICS_REPOSITORY    = "true"
    })
    scheduler = merge(local.common_environment, {
      STATE_DIRECTORY      = "/var/lib/compiler-optimizer"
      SERVICE_ENABLED      = "true"
      COORDINATOR_ENDPOINT = local.coordinator_rpc
      COORDINATOR_TLS      = "true"
      RABBITMQ_HOST        = local.coordinator_environment.RABBITMQ_HOST
      RABBITMQ_TLS         = "true"
      RABBITMQ_USER        = local.rabbitmq_user
      RABBITMQ_SECRET_ID   = local.coordinator_environment.RABBITMQ_SECRET_ID
      REDIS_HOST           = local.coordinator_environment.REDIS_HOST
      REDIS_TLS            = "true"
      REDIS_SECRET_ID      = local.coordinator_environment.REDIS_SECRET_ID
      METRICS_SERVICE      = "scheduler"
    })
    agent = merge(local.common_environment, {
      GRPC_HOST         = "0.0.0.0"
      GRPC_PORT         = tostring(local.ports.grpc)
      STATE_DIRECTORY   = "/var/lib/compiler-agent"
      EXECUTION_ENABLED = "false"
      TRANSFER_ENABLED  = "false"
      FLEET_ENABLED     = "false"
      MODEL_PROVIDER    = var.enable_bedrock ? "bedrock" : "none"
      MODEL_ID          = var.enable_bedrock ? var.bedrock_model_id : ""
      MODEL_REGION      = var.region
    })
  }

  # Docker's default capabilities minus CHOWN and FOWNER, for the volume-init containers.
  init_drop_capabilities = ["AUDIT_WRITE", "DAC_OVERRIDE", "FSETID", "KILL", "MKNOD", "NET_BIND_SERVICE", "NET_RAW", "SETFCAP", "SETGID", "SETPCAP", "SETUID", "SYS_CHROOT"]

  internal_ca_arn = aws_ssm_parameter.internal_ca.arn
  # Values injected at start; rotating credentials are read at connect time instead.
  service_secrets = {
    coordinator = {
      OPTIMIZER_API_TOKEN = aws_secretsmanager_secret.service["optimizer-api-token"].arn
      AGENT_API_TOKEN     = aws_secretsmanager_secret.service["agent-api-token"].arn
      RPC_TLS_CERT_PEM    = "${aws_secretsmanager_secret.tls["coordinator"].arn}:certificate::"
      RPC_TLS_KEY_PEM     = "${aws_secretsmanager_secret.tls["coordinator"].arn}:private_key::"
      AGENT_CA_PEM        = local.internal_ca_arn
    }
    scheduler = {
      OPTIMIZER_API_TOKEN = aws_secretsmanager_secret.service["optimizer-api-token"].arn
      COORDINATOR_CA_PEM  = local.internal_ca_arn
    }
    agent = {
      AGENT_API_TOKEN  = aws_secretsmanager_secret.service["agent-api-token"].arn
      RPC_TLS_CERT_PEM = "${aws_secretsmanager_secret.tls["agents"].arn}:certificate::"
      RPC_TLS_KEY_PEM  = "${aws_secretsmanager_secret.tls["agents"].arn}:private_key::"
    }
  }
}

# --- Internal TLS ----------------------------------------------------------------------
#
# Empty containers, like every other secret: `./project infra up` creates a CA, signs a
# coordinator and an agent certificate, stores {certificate, private_key} here and the CA
# certificate in the parameter below, then forgets the CA key. Rotation reissues all three.

resource "aws_secretsmanager_secret" "tls" {
  for_each                = toset(["coordinator", "agents"])
  name                    = "${var.project}/${var.environment}/internal-tls-${each.key}"
  description             = "TLS certificate and key for ${each.key} gRPC (internal CA)"
  kms_key_id              = aws_kms_key.secrets.arn
  recovery_window_in_days = local.secret_recovery_days
  tags                    = { Seed = "internal-ca" }
}

resource "aws_ssm_parameter" "internal_ca" {
  name        = "/${var.project}/${var.environment}/internal-ca"
  description = "Internal CA certificate that signs coordinator and agent gRPC certificates (public)"
  type        = "String"
  tier        = "Standard"
  value       = "pending: run ./project infra up"
  lifecycle {
    ignore_changes = [value]
  }
}

# --- Discovery and cluster ----------------------------------------------------------------

resource "aws_service_discovery_private_dns_namespace" "internal" {
  name        = local.namespace
  description = "${local.name} service discovery"
  vpc         = aws_vpc.main.id
}

resource "aws_service_discovery_service" "control" {
  for_each = { for key, service in local.control_services : key => service if service.discover }
  name     = each.value.role
  dns_config {
    namespace_id   = aws_service_discovery_private_dns_namespace.internal.id
    routing_policy = "MULTIVALUE"
    dns_records {
      type = "A"
      ttl  = 10
    }
  }
}

resource "aws_ecs_cluster" "main" {
  name = local.name
  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_ecs_cluster_capacity_providers" "main" {
  cluster_name       = aws_ecs_cluster.main.name
  capacity_providers = ["FARGATE"]
  default_capacity_provider_strategy {
    capacity_provider = "FARGATE"
    weight            = 1
  }
}

resource "aws_cloudwatch_log_group" "service" {
  for_each          = local.control_services
  name              = "/${var.project}/${var.environment}/ecs/${each.key}"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.logs.arn
}

# --- Execution role additions -----------------------------------------------------------

data "aws_iam_policy_document" "execution_tls" {
  for_each = {
    coordinator = [aws_secretsmanager_secret.tls["coordinator"].arn]
    scheduler   = []
    agents      = [aws_secretsmanager_secret.tls["agents"].arn]
    web         = []
  }
  statement {
    sid       = "InternalCaCertificate"
    actions   = ["ssm:GetParameters"]
    resources = [aws_ssm_parameter.internal_ca.arn]
  }
  dynamic "statement" {
    for_each = length(each.value) > 0 ? [1] : []
    content {
      sid       = "ServerCertificate"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = each.value
    }
  }
  dynamic "statement" {
    for_each = length(each.value) > 0 ? [1] : []
    content {
      sid       = "DecryptServerCertificate"
      actions   = ["kms:Decrypt"]
      resources = [aws_kms_key.secrets.arn]
      condition {
        test     = "StringEquals"
        variable = "kms:ViaService"
        values   = ["secretsmanager.${var.region}.amazonaws.com"]
      }
    }
  }
}

resource "aws_iam_role_policy" "execution_tls" {
  for_each = data.aws_iam_policy_document.execution_tls
  name     = "inject-internal-tls"
  role     = aws_iam_role.execution[each.key].id
  policy   = each.value.json
}

# --- Task definitions and services ----------------------------------------------------------

resource "aws_ecs_task_definition" "control" {
  for_each                 = local.control_services
  family                   = "${local.name}-${each.key}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = each.value.size.cpu
  memory                   = each.value.size.memory
  execution_role_arn       = aws_iam_role.execution[each.value.workload].arn
  task_role_arn            = aws_iam_role.task[each.value.workload].arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = local.cpu_architecture
  }

  # Fargate ephemeral storage; the image's ownership of these paths is kept.
  volume {
    name = "state"
  }
  volume {
    name = "tmp"
  }

  container_definitions = jsonencode([
    # Fargate creates these scratch volumes owned by root, and the service runs as a
    # non-root user. This one-shot container prepares them, exits, and only then does the
    # service start (dependsOn SUCCESS); the service keeps every restriction below.
    {
      name                   = "volume-init"
      image                  = local.app_image
      essential              = false
      user                   = "0"
      readonlyRootFilesystem = true
      entryPoint             = ["sh", "-c"]
      command = [
        "chmod 1777 /tmp && chown ${each.value.user} ${each.value.state} && chmod 0700 ${each.value.state}",
      ]
      linuxParameters = {
        # Fargate cannot add capabilities, so drop every default except CHOWN and FOWNER.
        capabilities = { drop = local.init_drop_capabilities }
      }
      mountPoints = [
        { sourceVolume = "state", containerPath = each.value.state, readOnly = false },
        { sourceVolume = "tmp", containerPath = "/tmp", readOnly = false },
      ]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.service[each.key].name
          awslogs-region        = var.region
          awslogs-stream-prefix = "volume-init"
        }
      }
    },
    {
      name                   = each.key
      image                  = local.app_image
      essential              = true
      dependsOn              = [{ containerName = "volume-init", condition = "SUCCESS" }]
      command                = ["--role", each.value.role]
      user                   = each.value.user
      readonlyRootFilesystem = true
      stopTimeout            = 30
      linuxParameters = {
        initProcessEnabled = true
        capabilities       = { drop = ["ALL"] }
      }
      portMappings = concat(
        each.value.role == "scheduler" ? [] : [
          { name = "grpc", containerPort = local.ports.grpc, protocol = "tcp" },
        ],
        [{ name = "health", containerPort = local.ports.health, protocol = "tcp" }],
      )
      environment = [
        for name, value in local.service_environment[each.value.workload == "agents" ? "agent" : each.value.role] :
        { name = name, value = value }
      ]
      secrets = [
        for name, arn in local.service_secrets[each.value.workload == "agents" ? "agent" : each.value.role] :
        { name = name, valueFrom = arn }
      ]
      mountPoints = [
        { sourceVolume = "state", containerPath = each.value.state, readOnly = false },
        { sourceVolume = "tmp", containerPath = "/tmp", readOnly = false },
      ]
      healthCheck = {
        command     = ["CMD", "python", "-m", "compiler_optimizer.runtime.healthcheck"]
        interval    = 10
        timeout     = 5
        retries     = 3
        startPeriod = 60
      }
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          awslogs-group         = aws_cloudwatch_log_group.service[each.key].name
          awslogs-region        = var.region
          awslogs-stream-prefix = each.key
          mode                  = "non-blocking"
          max-buffer-size       = "4m"
        }
      }
    }
  ])
}

resource "aws_ecs_service" "control" {
  for_each               = local.control_services
  name                   = each.key
  cluster                = aws_ecs_cluster.main.id
  task_definition        = aws_ecs_task_definition.control[each.key].arn
  desired_count          = local.release_ready ? each.value.count : 0
  launch_type            = "FARGATE"
  platform_version       = "LATEST"
  propagate_tags         = "SERVICE"
  enable_execute_command = false

  # Rolling replacement keeps the old tasks serving until new ones are healthy; a
  # rollout that never becomes healthy is rolled back by ECS itself.
  deployment_minimum_healthy_percent = 100
  deployment_maximum_percent         = 200
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  health_check_grace_period_seconds = each.key == "coordinator" && local.api_enabled ? 90 : null

  network_configuration {
    subnets          = local.subnet_ids.service
    security_groups  = [aws_security_group.workload[each.value.workload].id]
    assign_public_ip = false
  }

  dynamic "service_registries" {
    for_each = each.value.discover ? [1] : []
    content {
      registry_arn = aws_service_discovery_service.control[each.key].arn
    }
  }

  dynamic "load_balancer" {
    for_each = each.key == "coordinator" && local.api_enabled ? [1] : []
    content {
      target_group_arn = aws_lb_target_group.api[0].arn
      container_name   = "coordinator"
      container_port   = local.ports.grpc
    }
  }

  depends_on = [
    aws_iam_role_policy.execution_secrets,
    aws_iam_role_policy.execution_tls,
    aws_lb_listener.api,
  ]
}
