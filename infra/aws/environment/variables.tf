variable "environment" {
  type        = string
  description = "Deployment environment; each has its own state, network and secrets."
  validation {
    condition     = contains(["dev", "staging", "production"], var.environment)
    error_message = "environment must be dev, staging or production."
  }
}

variable "project" {
  type    = string
  default = "cmpe273-optimizer"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,30}$", var.project))
    error_message = "project must be 3-31 lowercase letters, digits or hyphens."
  }
}

variable "region" {
  type        = string
  description = "AWS region for every regional resource in this environment."
}

variable "cost_owner" {
  type        = string
  description = "Team or person accountable for spend. Set it in the git-ignored local tfvars."
  validation {
    condition     = length(trimspace(var.cost_owner)) > 0
    error_message = "cost_owner is required; set it in infra/aws/config/<env>.local.tfvars.json."
  }
}

variable "cost_center" {
  type    = string
  default = "cmpe273"
}

variable "expires_on" {
  type        = string
  default     = ""
  description = "ISO date after which a non-production environment should be torn down."
  validation {
    condition     = var.expires_on == "" || can(regex("^\\d{4}-\\d{2}-\\d{2}$", var.expires_on))
    error_message = "expires_on must be empty or YYYY-MM-DD."
  }
}

# --- Network ---------------------------------------------------------------

variable "vpc_cidr" {
  type    = string
  default = "10.40.0.0/16"
  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0)) && tonumber(split("/", var.vpc_cidr)[1]) <= 20
    error_message = "vpc_cidr must be a valid IPv4 CIDR of /20 or larger."
  }
}

variable "az_count" {
  type    = number
  default = 2
  validation {
    condition     = var.az_count >= 2 && var.az_count <= 3
    error_message = "az_count must be 2 or 3 so managed data services can be multi-AZ."
  }
}

variable "enable_nat_gateway" {
  type        = bool
  default     = false
  description = "One NAT gateway for general egress. Without it, private subnets reach AWS only via endpoints."
}

variable "interface_endpoints" {
  type        = list(string)
  description = "AWS interface endpoint service suffixes (for example ecr.api) placed in service subnets."
  default = [
    "ecr.api", "ecr.dkr", "logs", "monitoring", "secretsmanager", "kms", "sts",
    "ssm", "ssmmessages", "ec2messages", "autoscaling",
  ]
}

variable "endpoint_az_count" {
  type        = number
  default     = 1
  description = "Availability zones that host each interface endpoint (cost scales linearly)."
}

variable "flow_log_traffic" {
  type    = string
  default = "REJECT"
  validation {
    condition     = contains(["ACCEPT", "REJECT", "ALL"], var.flow_log_traffic)
    error_message = "flow_log_traffic must be ACCEPT, REJECT or ALL."
  }
}

# --- Workers and capacity --------------------------------------------------

variable "worker_architecture" {
  type    = string
  default = "arm64"
  validation {
    condition     = contains(["arm64", "x86_64"], var.worker_architecture)
    error_message = "worker_architecture must be arm64 or x86_64."
  }
}

variable "worker_instance_types" {
  type    = list(string)
  default = ["c7g.large"]
}

variable "worker_capacity" {
  type = object({
    min     = number
    desired = number
    max     = number
  })
  default = { min = 0, desired = 1, max = 2 }
  validation {
    condition = (
      var.worker_capacity.min >= 0 &&
      var.worker_capacity.min <= var.worker_capacity.desired &&
      var.worker_capacity.desired <= var.worker_capacity.max
    )
    error_message = "worker_capacity must satisfy 0 <= min <= desired <= max."
  }
}

variable "max_worker_ceiling" {
  type        = number
  default     = 8
  description = "Hard upper bound on worker instances in any environment; guards against runaway scaling."
  validation {
    condition     = var.max_worker_ceiling >= 1 && var.max_worker_ceiling <= 32
    error_message = "max_worker_ceiling must be between 1 and 32."
  }
}

variable "service_capacity" {
  type = object({
    coordinator_tasks = number
    scheduler_tasks   = number
    agent_tasks       = number
  })
  default     = { coordinator_tasks = 1, scheduler_tasks = 1, agent_tasks = 1 }
  description = "Maximum ECS tasks per control-plane service (agent_tasks applies to each agent role)."
}

# --- Model access ----------------------------------------------------------

variable "enable_bedrock" {
  type    = bool
  default = false
}

variable "bedrock_model_id" {
  type        = string
  default     = ""
  description = "Model or inference-profile ID the agents call when enable_bedrock is set, e.g. qwen.qwen3-coder-next or us.anthropic.claude-sonnet-4-6."
}

variable "bedrock_model_patterns" {
  type        = list(string)
  description = "Foundation-model and inference-profile ARN patterns agents may invoke."
  default = [
    "arn:aws:bedrock:*::foundation-model/anthropic.*",
    "arn:aws:bedrock:*:*:inference-profile/*anthropic.*",
    "arn:aws:bedrock:*::foundation-model/qwen.*",
    "arn:aws:bedrock:*:*:inference-profile/*qwen.*",
    "arn:aws:bedrock:*::foundation-model/amazon.*",
    "arn:aws:bedrock:*:*:inference-profile/*amazon.*",
    "arn:aws:bedrock:*::foundation-model/openai.*",
    "arn:aws:bedrock:*::foundation-model/deepseek.*",
    "arn:aws:bedrock:*::foundation-model/mistral.*",
    "arn:aws:bedrock:*::foundation-model/minimax.*",
    "arn:aws:bedrock:*::foundation-model/moonshotai.*",
  ]
}

# --- Managed data services (action R) ---------------------------------------

variable "database" {
  type = object({
    instance_class           = string
    multi_az                 = bool
    allocated_storage_gb     = number
    max_allocated_storage_gb = number
    backup_retention_days    = number
    rotation_days            = number
  })
  default = {
    instance_class           = "db.t4g.micro"
    multi_az                 = false
    allocated_storage_gb     = 20
    max_allocated_storage_gb = 50
    backup_retention_days    = 1
    rotation_days            = 30
  }
  description = "RDS for PostgreSQL holding coordinator state."
  validation {
    condition = (
      can(regex("^db\\.", var.database.instance_class)) &&
      var.database.allocated_storage_gb >= 20 &&
      var.database.max_allocated_storage_gb >= var.database.allocated_storage_gb &&
      var.database.backup_retention_days >= 1 && var.database.backup_retention_days <= 35 &&
      var.database.rotation_days >= 1 && var.database.rotation_days <= 365
    )
    error_message = "database needs a db.* class, >= 20 GB storage, 1-35 backup days and 1-365 rotation days."
  }
}

variable "broker" {
  type = object({
    instance_type   = string
    deployment_mode = string
  })
  default     = { instance_type = "mq.m7g.medium", deployment_mode = "SINGLE_INSTANCE" }
  description = "Amazon MQ for RabbitMQ broker size and topology."
  validation {
    condition = (
      contains(["SINGLE_INSTANCE", "CLUSTER_MULTI_AZ"], var.broker.deployment_mode) &&
      can(regex("^mq\\.(t3|m5|m7g)\\.", var.broker.instance_type)) &&
      !(var.broker.deployment_mode == "CLUSTER_MULTI_AZ" && startswith(var.broker.instance_type, "mq.t3."))
    )
    error_message = "broker needs an mq.t3/m5/m7g instance (RabbitMQ 3.13); clusters cannot use mq.t3."
  }
}

variable "cache" {
  type = object({
    node_type = string
    nodes     = number
  })
  default     = { node_type = "cache.t4g.micro", nodes = 1 }
  description = "ElastiCache (Valkey) quarantine cache. Two or more nodes enable Multi-AZ failover."
  validation {
    condition     = can(regex("^cache\\.", var.cache.node_type)) && var.cache.nodes >= 1 && var.cache.nodes <= 3
    error_message = "cache needs a cache.* node type and 1-3 nodes."
  }
}

# --- Retention, teardown and cost -----------------------------------------

variable "data_protection" {
  type        = string
  default     = "destroy"
  description = "retain: long recovery windows and guarded teardown. destroy: disposable environment."
  validation {
    condition     = contains(["retain", "destroy"], var.data_protection)
    error_message = "data_protection must be retain or destroy."
  }
}

variable "log_retention_days" {
  type    = number
  default = 14
  validation {
    condition = contains(
      [1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653],
      var.log_retention_days,
    )
    error_message = "log_retention_days must be a CloudWatch Logs retention value."
  }
}

variable "artifact_retention_days" {
  type        = number
  default     = 30
  description = "Days S3 keeps superseded or deleted artifact versions. Live artifacts never expire."
}

variable "evidence_retention_days" {
  type        = number
  default     = 365
  description = "Minimum Object Lock retention for every artifact version in retained environments."
}

variable "monthly_budget_usd" {
  type = number
  validation {
    condition     = var.monthly_budget_usd > 0 && var.monthly_budget_usd <= 2000
    error_message = "monthly_budget_usd must be between 0 and 2000."
  }
}

variable "budget_alert_emails" {
  type        = list(string)
  description = "Budget recipients. Set them in the git-ignored local tfvars, not committed files."
  validation {
    condition     = length(var.budget_alert_emails) > 0
    error_message = "Set at least one budget_alert_emails entry in infra/aws/config/<env>.local.tfvars.json."
  }
}

# --- Deployed release (action S/T) ------------------------------------------------

variable "release_images" {
  type = object({
    app      = string
    compiler = string
  })
  default     = { app = "", compiler = "" }
  description = "Digest references from the release pointer. `./project infra` reads /<project>/<env>/release and passes them; empty until the first release, which keeps services and workers at zero."
  validation {
    condition = alltrue([
      for reference in values(var.release_images) :
      reference == "" || can(regex("^[a-z0-9.-]+(:[0-9]+)?/[a-z0-9._/-]+@sha256:[0-9a-f]{64}$", reference))
    ])
    error_message = "release_images must be empty or repository@sha256 digest references."
  }
}

# --- Client API (action T) -------------------------------------------------------

variable "api_allowed_cidrs" {
  type        = list(string)
  default     = []
  description = "IPv4 CIDRs that may reach the HTTPS/gRPC endpoint. Empty: no public endpoint. Set it in the git-ignored local tfvars."
  validation {
    condition     = alltrue([for cidr in var.api_allowed_cidrs : can(cidrhost(cidr, 0)) && cidr != "0.0.0.0/0"])
    error_message = "api_allowed_cidrs must be IPv4 CIDRs; 0.0.0.0/0 is refused, list the client networks instead."
  }
}

variable "api_domain_name" {
  type        = string
  default     = ""
  description = "DNS name clients use for the endpoint (for example optimizer-staging.example.com)."
}

variable "api_hosted_zone_id" {
  type        = string
  default     = ""
  description = "Route 53 public hosted zone for api_domain_name. With it, Terraform issues and validates the certificate and creates the alias record."
}

variable "api_certificate_arn" {
  type        = string
  default     = ""
  description = "Existing ACM certificate for api_domain_name, when DNS is not in Route 53. The DNS record is then created by hand."
}

# --- Control plane sizing (action T) ----------------------------------------------

variable "task_size" {
  type = object({
    coordinator = object({ cpu = number, memory = number })
    scheduler   = object({ cpu = number, memory = number })
    agent       = object({ cpu = number, memory = number })
  })
  default = {
    coordinator = { cpu = 512, memory = 1024 }
    scheduler   = { cpu = 256, memory = 512 }
    agent       = { cpu = 256, memory = 512 }
  }
  description = "Fargate CPU units and MiB per task."
}

# --- Worker hosts (action U) -------------------------------------------------------

variable "worker_ami_parameter" {
  type        = string
  default     = ""
  description = "SSM parameter naming the worker AMI. Empty: the Amazon Linux 2023 image for worker_architecture."
}

variable "worker_volume_gb" {
  type    = number
  default = 40
  validation {
    condition     = var.worker_volume_gb >= 30 && var.worker_volume_gb <= 500
    error_message = "worker_volume_gb must be 30-500 (toolchain images need about 10 GB)."
  }
}

variable "worker_drain_seconds" {
  type        = number
  default     = 900
  description = "How long scale-in waits for a worker to finish its active lease before termination continues."
  validation {
    condition     = var.worker_drain_seconds >= 60 && var.worker_drain_seconds <= 3600
    error_message = "worker_drain_seconds must be 60-3600."
  }
}

# --- Monitoring (action V) ---------------------------------------------------------

variable "alarm_emails" {
  type        = list(string)
  default     = []
  description = "Alarm recipients. Set them in the git-ignored local tfvars; each must confirm the SNS subscription email."
}

variable "alarm_thresholds" {
  type = object({
    oldest_task_seconds      = number
    worker_heartbeat_seconds = number
    errors_per_5_minutes     = number
    model_calls_per_hour     = number
    model_tokens_per_hour    = number
  })
  default = {
    oldest_task_seconds      = 1800
    worker_heartbeat_seconds = 60
    errors_per_5_minutes     = 5
    model_calls_per_hour     = 500
    model_tokens_per_hour    = 2000000
  }
}

# --- Web frontend (web.tf) -------------------------------------------------------------

variable "web_domain_name" {
  type        = string
  default     = ""
  description = "DNS name of the browser frontend (for example optimizer.example.com). Empty: no frontend. Set it in the git-ignored local tfvars."
}

variable "web_hosted_zone_id" {
  type        = string
  default     = ""
  description = "Route 53 public hosted zone for web_domain_name. With it, Terraform issues and validates the certificate and creates the alias record."
}

variable "web_certificate_arn" {
  type        = string
  default     = ""
  description = "Existing ACM certificate for web_domain_name, when DNS is not in Route 53. The DNS record is then created by hand."
}

variable "web_allowed_cidrs" {
  type        = list(string)
  default     = ["0.0.0.0/0"]
  description = "IPv4 CIDRs that may open the frontend. The default is everyone: the frontend has no login, so web_rate_limit and the worker ceiling bound what visitors can spend."
  validation {
    condition     = length(var.web_allowed_cidrs) > 0 && alltrue([for cidr in var.web_allowed_cidrs : can(cidrhost(cidr, 0))])
    error_message = "web_allowed_cidrs must list at least one IPv4 CIDR."
  }
}

variable "web_rate_limit" {
  type        = number
  default     = 2000
  description = "AWS WAF limit on requests per client IP in any 5 minutes. One open task page polls every 2 s (about 150 requests), and a campus network shares one IP, so this allows about a dozen open pages per IP. 0 disables the web ACL."
  validation {
    condition     = var.web_rate_limit == 0 || (var.web_rate_limit >= 100 && var.web_rate_limit <= 20000000)
    error_message = "web_rate_limit must be 0 or 100-20000000 (the AWS WAF range)."
  }
}

variable "web_task_size" {
  type        = object({ cpu = number, memory = number })
  default     = { cpu = 256, memory = 512 }
  description = "Fargate CPU units and MiB for the single frontend task."
}

variable "credentials_seeded" {
  type        = bool
  default     = false
  description = "Set by `./project infra`: the broker and cache secrets have values, so their rotation can be configured."
}

# --- Prometheus and Grafana (observability.tf) -----------------------------------------------

variable "enable_monitoring_ui" {
  type        = bool
  default     = false
  description = "Run Prometheus and Grafana (the local observability stack) behind the web load balancer. Needs web_domain_name with web_hosted_zone_id, and images copied by `./project release mirror-monitoring`."
}

variable "monitoring_allowed_cidrs" {
  type        = list(string)
  default     = []
  description = "IPv4 CIDRs that may open Grafana and Prometheus. Empty: api_allowed_cidrs. At most 4 (one load balancer rule condition)."
  validation {
    condition     = length(var.monitoring_allowed_cidrs) <= 4 && alltrue([for cidr in var.monitoring_allowed_cidrs : can(cidrhost(cidr, 0)) && cidr != "0.0.0.0/0"])
    error_message = "monitoring_allowed_cidrs must be at most 4 IPv4 CIDRs, not 0.0.0.0/0."
  }
}

variable "monitoring_images" {
  type        = map(string)
  description = "ECR tags of the mirrored images: the versions pinned in compose.yaml (Grafana with its offline plugins, tools/release.py GRAFANA_PLUGINS)."
  default = {
    prometheus = "v3.13.5"
    grafana    = "v13.2.3-prometheus-13.3.2"
  }
}

variable "monitoring_task_size" {
  type = object({ cpu = number, memory = number })
  default = {
    cpu    = 512
    memory = 1024
  }
}

variable "monitoring_retention" {
  type        = string
  default     = "7d"
  description = "Prometheus retention on the task's ephemeral storage (lost when the task is replaced)."
}
