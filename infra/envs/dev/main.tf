# Personal dev environments: one Terraform workspace per teammate.
#   ./penv up            (workspace = your username → environment "dev-<you>")
#
# Same cluster profile as prod; only cost/lifetime switches differ.

terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # bucket/region come from `./penv` (-backend-config); state lands at
  # s3://<state-bucket>/env/<workspace>/dev/terraform.tfstate
  backend "s3" {
    key                  = "dev/terraform.tfstate"
    workspace_key_prefix = "env"
    use_lockfile         = true
  }
}

locals {
  env_name = "dev-${terraform.workspace}"
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = "prima"
      Env       = local.env_name
      Owner     = terraform.workspace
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

  spot          = var.spot
  idle_shutdown = true
  managed_db    = false
  backups       = false
}

check "personal_workspace" {
  assert {
    condition     = terraform.workspace != "default"
    error_message = "Use a personal workspace (./penv up does this for you)."
  }
}
