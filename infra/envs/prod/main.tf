# Prod: the shared environment that holds the official results and is the Part 5
# destroy/restore target. Changed only through merged PRs (deploy-prod workflow) or
# `./penv prod-apply`.
#
# Same cluster profile as dev; only cost/lifetime switches differ.

terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # bucket/region come from `./penv` (-backend-config)
  backend "s3" {
    key          = "prod/terraform.tfstate"
    use_lockfile = true
  }
}

locals {
  env_name = "prod"
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = "prima"
      Env       = local.env_name
      Owner     = "team"
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}

module "env" {
  source = "../../modules/environment"

  env_name  = local.env_name
  region    = var.region
  nodes     = var.nodes
  profile   = var.profile
  model     = var.model
  model_url = var.model_url
  image     = "${var.image_repo}:${var.image_tag}"

  models_bucket = "prima-models-${data.aws_caller_identity.current.account_id}"
  backup_bucket = "prima-backups-${data.aws_caller_identity.current.account_id}"
  ghcr_user     = var.ghcr_user

  spot          = false
  idle_shutdown = false
  managed_db    = true
  backups       = true
}
