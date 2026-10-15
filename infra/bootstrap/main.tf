# One-time, long-lived shared resources. Applied once by one person; never destroyed.
#
#   state bucket    Terraform state for every environment (S3 lockfile locking)
#   models bucket   .gguf files, read-only for nodes
#   backup bucket   prod's nightly DB dumps + results; lives here so it survives
#                   destroying prod (Part 5 restore source)
#   GHCR token      SSM parameter nodes use to pull the private node image
#   budget alerts   e-mail at 50/80/100% of the monthly limit
#   GitHub OIDC     roles CI assumes: read-only for PR plans, deploy for prod
#
# Bucket names are prima-<purpose>-<account-id>; environments derive them the same way.

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = "prima"
      Env       = "shared"
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  buckets = {
    state   = "prima-tfstate-${local.account_id}"
    models  = "prima-models-${local.account_id}"
    backups = "prima-backups-${local.account_id}"
  }
}

# ---------------------------------------------------------------- buckets

resource "aws_s3_bucket" "this" {
  for_each = local.buckets
  bucket   = each.value

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each                = aws_s3_bucket.this
  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "versioned" {
  for_each = toset(["state", "backups"])
  bucket   = aws_s3_bucket.this[each.key].id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.this["backups"].id

  rule {
    id     = "expire-old-backups"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }
}

# ---------------------------------------------------------------- image pull token

# Value is set by hand once and never stored in Terraform:
#   aws ssm put-parameter --name /prima/ghcr-pull-token --type SecureString \
#     --overwrite --value <github token with read:packages>
resource "aws_ssm_parameter" "ghcr_token" {
  name        = var.ghcr_token_parameter_name
  description = "Read-only GitHub token for pulling ghcr.io prima-node images"
  type        = "SecureString"
  value       = "set-me-with-aws-ssm-put-parameter"

  lifecycle {
    ignore_changes = [value]
  }
}

# ---------------------------------------------------------------- budget alerts

resource "aws_budgets_budget" "monthly" {
  count        = var.enable_budget ? 1 : 0
  name         = "prima-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  # AWS requires a subscriber per notification, so alerts need at least one e-mail
  dynamic "notification" {
    for_each = length(var.budget_emails) > 0 ? [50, 80, 100] : []
    content {
      comparison_operator        = "GREATER_THAN"
      threshold                  = notification.value
      threshold_type             = "PERCENTAGE"
      notification_type          = "ACTUAL"
      subscriber_email_addresses = var.budget_emails
    }
  }
}

# ---------------------------------------------------------------- GitHub Actions OIDC

resource "aws_iam_openid_connect_provider" "github" {
  count          = var.enable_github_oidc ? 1 : 0
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

# GitHub's OIDC "sub" claim names the repo either by name or, for orgs using GitHub's
# immutable subject format (this one does), by name@id. Accept both.
locals {
  github_repo_name = split("/", var.github_repo)[1]
  github_sub_prefixes = [
    "repo:${var.github_repo}",
    "repo:${split("/", var.github_repo)[0]}@${var.github_owner_id}/${local.github_repo_name}@${var.github_repo_id}",
  ]
}

data "aws_iam_policy_document" "github_trust" {
  for_each = var.enable_github_oidc ? {
    # PR workflows: read-only, for `terraform plan` comments
    plan = "pull_request"
    # Prod deploys: the manual deploy-prod workflow, only from main
    deploy = "ref:refs/heads/main"
  } : {}

  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github[0].arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [for prefix in local.github_sub_prefixes : "${prefix}:${each.value}"]
    }
  }
}

resource "aws_iam_role" "github" {
  for_each           = data.aws_iam_policy_document.github_trust
  name               = "prima-ci-${each.key}"
  assume_role_policy = each.value.json
}

resource "aws_iam_role_policy_attachment" "github_plan" {
  count      = var.enable_github_oidc ? 1 : 0
  role       = aws_iam_role.github["plan"].name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

resource "aws_iam_role_policy_attachment" "github_deploy" {
  count      = var.enable_github_oidc ? 1 : 0
  role       = aws_iam_role.github["deploy"].name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}

# ---------------------------------------------------------------- team access to prod

# Teammates sign in to their own AWS accounts and assume this role to work on prod
# (./penv prod-access sets it up; prod commands then switch to it automatically).
# No IAM users or access keys are created here, so no secrets change hands: listing
# a teammate's 12-digit account ID grants access, removing it revokes access.
data "aws_iam_policy_document" "team_trust" {
  count = length(var.team_account_ids) > 0 ? 1 : 0

  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [for id in var.team_account_ids : "arn:aws:iam::${id}:root"]
    }
  }
}

resource "aws_iam_role" "team" {
  count                = length(var.team_account_ids) > 0 ? 1 : 0
  name                 = "prima-team"
  description          = "Teammates' access to prod from their own AWS accounts"
  assume_role_policy   = data.aws_iam_policy_document.team_trust[0].json
  max_session_duration = 4 * 3600
}

# Admin, because ./penv prod-apply creates IAM roles for the nodes. Everyday prod use
# (run, status, ssh, prod-stop) needs far less; tighten this if the team prefers.
resource "aws_iam_role_policy_attachment" "team" {
  count      = length(var.team_account_ids) > 0 ? 1 : 0
  role       = aws_iam_role.team[0].name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}
