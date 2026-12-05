# Account-level release resources (action S): image repositories shared by every
# environment, so a release is built once and promoted by digest, and the GitHub
# OIDC roles that let workflows publish and deploy without stored AWS access keys.
# Applied with `./project infra release-up`; state lives beside the environments.

terraform {
  required_version = ">= 1.5.0, < 2.0.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.80"
    }
  }
  backend "s3" {}
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = var.project
      Component = "release"
      CostOwner = var.cost_owner
      CostScope = "${var.project}-release"
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}

data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  # app: coordinator, scheduler, worker and agent services (multi-arch Python image).
  # compiler: the trusted sandbox toolchain; each platform's image labels its target.
  # prometheus, grafana: upstream images pinned in compose.yaml, copied by
  # `./project release mirror-monitoring` (private subnets cannot reach Docker Hub).
  repositories = toset(["app", "compiler", "prometheus", "grafana"])
  oidc_host    = "token.actions.githubusercontent.com"
  oidc_arn = (
    var.create_github_oidc_provider
    ? aws_iam_openid_connect_provider.github[0].arn
    : "arn:${local.partition}:iam::${local.account_id}:oidc-provider/${local.oidc_host}"
  )
  release_parameter_arns = {
    for environment in var.deploy_environments : environment =>
    "arn:${local.partition}:ssm:${var.region}:${local.account_id}:parameter/${var.project}/${environment}/release"
  }
}

# --- Image repositories ------------------------------------------------------------

resource "aws_ecr_repository" "image" {
  for_each = local.repositories
  name     = "${var.project}/${each.key}"
  # A published tag always names the same digest; releases are never rewritten.
  image_tag_mutability = "IMMUTABLE"
  force_delete         = false

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
  }
}

resource "aws_ecr_lifecycle_policy" "image" {
  for_each   = aws_ecr_repository.image
  repository = each.value.name
  # Platform images of a release carry their own tags (v1.2.3-amd64), so expiring
  # untagged images never removes a platform still referenced by a release index.
  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Remove abandoned untagged uploads"
        selection = {
          tagStatus   = "untagged"
          countType   = "sinceImagePushed"
          countUnit   = "days"
          countNumber = 14
        }
        action = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "Keep the newest release images (index plus one per platform)"
        selection = {
          tagStatus     = "tagged"
          tagPrefixList = ["v"]
          countType     = "imageCountMoreThan"
          countNumber   = var.retained_release_images
        }
        action = { type = "expire" }
      },
    ]
  })
}

# --- GitHub Actions identity -------------------------------------------------------

resource "aws_iam_openid_connect_provider" "github" {
  count           = var.create_github_oidc_provider ? 1 : 0
  url             = "https://${local.oidc_host}"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1"]
}

# Publishing is allowed only from release tags of this one repository.
data "aws_iam_policy_document" "publisher_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.oidc_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringLike"
      variable = "${local.oidc_host}:sub"
      values   = ["repo:${var.github_repository}:ref:refs/tags/v*"]
    }
  }
}

resource "aws_iam_role" "publisher" {
  name                 = "${var.project}-release-publisher"
  description          = "GitHub Actions: build, push and scan release images"
  assume_role_policy   = data.aws_iam_policy_document.publisher_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "publisher" {
  statement {
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:CompleteLayerUpload",
      "ecr:DescribeImageScanFindings",
      "ecr:DescribeImages",
      "ecr:GetDownloadUrlForLayer",
      "ecr:InitiateLayerUpload",
      "ecr:PutImage",
      "ecr:UploadLayerPart",
    ]
    resources = [for repository in aws_ecr_repository.image : repository.arn]
  }
}

resource "aws_iam_role_policy" "publisher" {
  name   = "publish-release-images"
  role   = aws_iam_role.publisher.id
  policy = data.aws_iam_policy_document.publisher.json
}

# Deploying to an environment is allowed only from jobs bound to the GitHub
# environment of the same name, so its protection rules and reviewers apply.
data "aws_iam_policy_document" "deployer_trust" {
  for_each = toset(var.deploy_environments)
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.oidc_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = ["repo:${var.github_repository}:environment:${each.key}"]
    }
  }
}

resource "aws_iam_role" "deployer" {
  for_each             = toset(var.deploy_environments)
  name                 = "${var.project}-${each.key}-deployer"
  description          = "GitHub Actions: promote and roll back releases in ${each.key}"
  assume_role_policy   = data.aws_iam_policy_document.deployer_trust[each.key].json
  max_session_duration = 3600
}

# The release pointer (/project/env/release) is the single deployed-release record;
# its parameter history is the rollback list. Deploying (actions T/U) registers task
# definition revisions with the promoted digests, rolls the environment's ECS services
# and refreshes its worker hosts, which read the pointer at boot.
data "aws_iam_policy_document" "deployer" {
  for_each = toset(var.deploy_environments)
  statement {
    actions = [
      "ssm:GetParameter",
      "ssm:GetParameterHistory",
      "ssm:PutParameter",
    ]
    resources = [local.release_parameter_arns[each.key]]
  }
  statement {
    actions = ["ssm:GetParameter"]
    resources = [
      "arn:${local.partition}:ssm:${var.region}:${local.account_id}:parameter/${var.project}/${each.key}/environment",
    ]
  }
  statement {
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    actions = [
      "ecr:BatchCheckLayerAvailability",
      "ecr:BatchGetImage",
      "ecr:DescribeImageScanFindings",
      "ecr:DescribeImages",
      "ecr:GetDownloadUrlForLayer",
    ]
    resources = [for repository in aws_ecr_repository.image : repository.arn]
  }
  statement {
    sid       = "ReadServices"
    actions   = ["ecs:DescribeServices", "ecs:DescribeTaskDefinition", "ecs:ListTasks", "ecs:DescribeTasks"]
    resources = ["*"]
  }
  statement {
    sid       = "RegisterRevisions"
    actions   = ["ecs:RegisterTaskDefinition"]
    resources = ["*"]
  }
  statement {
    sid     = "RollServices"
    actions = ["ecs:UpdateService"]
    resources = [
      "arn:${local.partition}:ecs:${var.region}:${local.account_id}:service/${var.project}-${each.key}/*",
    ]
  }
  statement {
    sid     = "PassServiceRoles"
    actions = ["iam:PassRole"]
    resources = [
      "arn:${local.partition}:iam::${local.account_id}:role/${var.project}-${each.key}-*-execution",
      "arn:${local.partition}:iam::${local.account_id}:role/${var.project}-${each.key}-*-task",
    ]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ecs-tasks.amazonaws.com"]
    }
  }
  statement {
    sid       = "ReadHealth"
    actions   = ["elasticloadbalancing:DescribeTargetHealth", "autoscaling:DescribeAutoScalingGroups", "autoscaling:DescribeInstanceRefreshes"]
    resources = ["*"]
  }
  statement {
    sid     = "RefreshWorkers"
    actions = ["autoscaling:StartInstanceRefresh"]
    resources = [
      "arn:${local.partition}:autoscaling:${var.region}:${local.account_id}:autoScalingGroup:*:autoScalingGroupName/${var.project}-${each.key}-workers",
    ]
  }
}

resource "aws_iam_role_policy" "deployer" {
  for_each = toset(var.deploy_environments)
  name     = "promote-releases"
  role     = aws_iam_role.deployer[each.key].id
  policy   = data.aws_iam_policy_document.deployer[each.key].json
}

# --- Evidence (actions V and W) ---------------------------------------------------------
# Account-level, so tearing an environment down never removes designated evidence:
# acceptance runs, cloud evaluations and task results preserved before teardown, under
# <environment>/. Versioned and never overwritten in place; nothing expires automatically.

resource "aws_s3_bucket" "evidence" {
  bucket        = "${var.project}-evidence-${local.account_id}-${var.region}"
  force_destroy = false
}

resource "aws_s3_bucket_ownership_controls" "evidence" {
  bucket = aws_s3_bucket.evidence.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "evidence" {
  bucket                  = aws_s3_bucket.evidence.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "evidence" {
  bucket = aws_s3_bucket.evidence.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "evidence" {
  bucket = aws_s3_bucket.evidence.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "evidence" {
  bucket = aws_s3_bucket.evidence.id
  rule {
    id     = "abandoned-uploads"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
  depends_on = [aws_s3_bucket_versioning.evidence]
}

data "aws_iam_policy_document" "evidence" {
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.evidence.arn, "${aws_s3_bucket.evidence.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "evidence" {
  bucket     = aws_s3_bucket.evidence.id
  policy     = data.aws_iam_policy_document.evidence.json
  depends_on = [aws_s3_bucket_public_access_block.evidence]
}
