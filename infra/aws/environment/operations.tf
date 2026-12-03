# Restore verification (action V).
#
# `./project ops restore-check` restores the database to a point in time as a separate
# instance named <env>-state-restore-<timestamp> with its own RDS-managed login, then calls
# the in-VPC service-check function in "consistency" mode against it. The function may read
# only the login secrets RDS creates for such restored instances, and nothing else.

data "aws_iam_policy_document" "restore_check" {
  statement {
    sid       = "RestoredDatabaseLogin"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["arn:${local.partition}:secretsmanager:${var.region}:${local.account_id}:secret:rds!db-*"]
    condition {
      test     = "StringLike"
      variable = "secretsmanager:ResourceTag/aws:rds:primaryDBInstanceArn"
      values   = ["arn:${local.partition}:rds:${var.region}:${local.account_id}:db:${local.name}-state-restore-*"]
    }
  }
  statement {
    sid       = "ListArtifacts"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.artifacts.arn}/${local.artifact_prefix}/*"]
  }
}

resource "aws_iam_role_policy" "restore_check" {
  name   = "verify-restored-database"
  role   = aws_iam_role.function["service-check"].id
  policy = data.aws_iam_policy_document.restore_check.json
}
