data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

data "aws_availability_zones" "available" {
  state = "available"
  filter {
    name   = "opt-in-status"
    values = ["opt-in-not-required"]
  }
}

locals {
  name       = "${var.project}-${var.environment}"
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  azs        = slice(data.aws_availability_zones.available.names, 0, var.az_count)
  retain     = var.data_protection == "retain"

  tags = merge(
    {
      Project        = var.project
      Environment    = var.environment
      CostOwner      = var.cost_owner
      CostCenter     = var.cost_center
      CostScope      = "${var.project}-${var.environment}"
      ManagedBy      = "terraform"
      Repository     = "CMPE273_Group11"
      DataProtection = var.data_protection
      Teardown       = local.retain ? "protected" : "allowed"
    },
    var.expires_on == "" ? {} : { ExpiresOn = var.expires_on },
  )

  # Private subnets must reach these AWS APIs to pull images, ship logs, read secrets
  # and settings, and (workers) complete Auto Scaling lifecycle actions.
  required_endpoints = ["ecr.api", "ecr.dkr", "logs", "secretsmanager", "ssm", "autoscaling"]
  missing_endpoints  = setsubtract(local.required_endpoints, var.interface_endpoints)
  endpoint_services = toset(concat(
    var.interface_endpoints,
    var.enable_bedrock && !var.enable_nat_gateway ? ["bedrock-runtime"] : [],
    # Prometheus finds the EC2 workers through the EC2 API (observability.tf).
    var.enable_monitoring_ui && !var.enable_nat_gateway ? ["ec2"] : [],
  ))

  # Every secret is created empty; `./project infra up` seeds random values in memory.
  secrets = {
    rabbitmq-password      = "Amazon MQ (RabbitMQ) application user password"
    redis-auth-token       = "ElastiCache quarantine cache AUTH token"
    agent-api-token        = "Bearer token between the coordinator and agent RPC services"
    optimizer-api-token    = "Operator bearer token for submission, transfer and worker RPCs"
    grafana-admin-password = "Grafana administrator password"
    web-admin-password     = "Website admin dashboard password (HTTP Basic, user admin)"
  }

  # Least privilege: each workload's execution role reads only the secrets it injects.
  workload_secrets = {
    coordinator = ["rabbitmq-password", "redis-auth-token", "agent-api-token", "optimizer-api-token"]
    scheduler   = ["rabbitmq-password", "redis-auth-token", "optimizer-api-token"]
    agents      = ["agent-api-token"]
    monitoring  = ["grafana-admin-password"]
    worker      = ["rabbitmq-password", "redis-auth-token", "optimizer-api-token"]
    web         = ["optimizer-api-token", "agent-api-token", "web-admin-password"]
  }
  ecs_workloads = toset(["coordinator", "scheduler", "agents", "monitoring", "web"])

  kms_deletion_window  = local.retain ? 30 : 7
  secret_recovery_days = local.retain ? 30 : 0

  # Actions T and U: nothing runs until a release has been promoted to this environment.
  release_ready = var.release_images.app != "" && var.release_images.compiler != ""
  api_enabled   = length(var.api_allowed_cidrs) > 0
  api_zone      = var.api_hosted_zone_id != ""
  web_enabled   = var.web_domain_name != ""
  web_zone      = var.web_hosted_zone_id != ""
  # Public load balancer subnets exist for the gRPC API, the web frontend or both.
  public_ingress = local.api_enabled || local.web_enabled
  # Fargate and the worker hosts share the architecture that releases are validated on.
  cpu_architecture = var.worker_architecture == "arm64" ? "ARM64" : "X86_64"
}

# Plan-time guards: fail before any change instead of after a partial apply.
resource "terraform_data" "guards" {
  lifecycle {
    precondition {
      condition     = var.enable_nat_gateway || length(local.missing_endpoints) == 0
      error_message = "Without a NAT gateway, interface_endpoints must include ecr.api, ecr.dkr, logs and secretsmanager."
    }
    precondition {
      condition     = !var.enable_bedrock || can(regex("^[A-Za-z0-9._:/-]{1,200}$", var.bedrock_model_id))
      error_message = "enable_bedrock needs bedrock_model_id (the agents refuse to start without MODEL_ID)."
    }
    precondition {
      condition = !var.enable_monitoring_ui || (
        var.web_domain_name != "" && var.web_hosted_zone_id != "" &&
        length(var.monitoring_allowed_cidrs) + length(var.api_allowed_cidrs) > 0 &&
        (length(var.monitoring_allowed_cidrs) > 0 || length(var.api_allowed_cidrs) <= 4)
      )
      error_message = "enable_monitoring_ui needs web_domain_name with web_hosted_zone_id, and monitoring_allowed_cidrs (or at most 4 api_allowed_cidrs) to restrict access."
    }
    precondition {
      condition     = var.worker_capacity.max <= var.max_worker_ceiling
      error_message = "worker_capacity.max exceeds max_worker_ceiling."
    }
    precondition {
      condition     = var.endpoint_az_count >= 1 && var.endpoint_az_count <= var.az_count
      error_message = "endpoint_az_count must be between 1 and az_count."
    }
    precondition {
      condition     = var.environment == "production" || var.expires_on != ""
      error_message = "Non-production environments need expires_on so they are torn down."
    }
    precondition {
      condition     = var.environment != "production" || local.retain
      error_message = "production must use data_protection = \"retain\"."
    }
    precondition {
      condition = alltrue([
        for t in var.worker_instance_types :
        (var.worker_architecture == "arm64") == can(regex("^[a-z]+[0-9]+[a-z]*g[a-z]*\\.", t))
      ])
      error_message = "worker_instance_types must match worker_architecture (Graviton 'g' families for arm64 only)."
    }
    precondition {
      condition = alltrue([
        for c in values(var.service_capacity) : c >= 1 && c <= 4
      ])
      error_message = "Each service_capacity value must be between 1 and 4."
    }
    precondition {
      condition     = alltrue([for t in var.worker_instance_types : !can(regex("^t[0-9]", t))])
      error_message = "Burstable (t*) instances are refused for workers: CPU credits distort measurements."
    }
    precondition {
      condition = !local.api_enabled || (
        var.api_domain_name != "" && (var.api_hosted_zone_id != "") != (var.api_certificate_arn != "")
      )
      error_message = "api_allowed_cidrs needs api_domain_name and exactly one of api_hosted_zone_id or api_certificate_arn."
    }
    precondition {
      condition     = !local.web_enabled || ((var.web_hosted_zone_id != "") != (var.web_certificate_arn != ""))
      error_message = "web_domain_name needs exactly one of web_hosted_zone_id or web_certificate_arn."
    }
  }
}
