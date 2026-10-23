# A complete prima environment: network + IAM + data store + node cluster.
#
# envs/dev and envs/prod both call this module with the same cluster profile. They
# differ only in the four switches below, which change cost and lifetime but not how
# the cluster behaves:
#   spot           cheap spot instances that terminate when idle/interrupted (dev)
#   idle_shutdown  power nodes off after 60 idle minutes (dev)
#   managed_db     RDS Postgres instead of a container on node 0 (prod)
#   backups        nightly backups + restore-if-empty on boot (prod)

data "aws_caller_identity" "current" {}

locals {
  name       = "prima-${var.env_name}"
  account_id = data.aws_caller_identity.current.account_id
  ghcr_token_parameter_arn = format(
    "arn:aws:ssm:%s:%s:parameter/%s",
    var.region, local.account_id, trimprefix(var.ghcr_token_parameter_name, "/")
  )
}

module "network" {
  source = "../network"

  name   = local.name
  region = var.region
  cidr   = var.vpc_cidr
}

module "data_store" {
  source = "../data_store"

  name                 = local.name
  account_id           = local.account_id
  managed_db           = var.managed_db
  versioned            = var.backups
  force_destroy        = true
  db_subnet_ids        = module.network.db_subnet_ids
  db_security_group_id = module.network.db_security_group_id
  postgres_version     = var.postgres_version
}

module "iam" {
  source = "../iam"

  name                     = local.name
  models_bucket_arn        = "arn:aws:s3:::${var.models_bucket}"
  results_bucket_arn       = module.data_store.results_bucket_arn
  backup_bucket_arn        = var.backups ? "arn:aws:s3:::${var.backup_bucket}" : null
  backup_prefix            = var.env_name
  ghcr_token_parameter_arn = local.ghcr_token_parameter_arn
  db_secret_arn            = module.data_store.db_secret_arn
}

module "cluster" {
  source = "../prima_cluster"

  name                      = local.name
  region                    = var.region
  nodes                     = var.nodes
  profile                   = var.profile
  image                     = var.image
  ghcr_user                 = var.ghcr_user
  ghcr_token_parameter_name = var.ghcr_token_parameter_name
  models_bucket             = var.models_bucket
  model                     = var.model
  model_url                 = var.model_url
  results_bucket            = module.data_store.results_bucket
  subnet_id                 = module.network.node_subnet_id
  subnet_cidr               = module.network.node_subnet_cidr
  ring_security_group_id    = module.network.ring_security_group_id
  instance_profile_name     = module.iam.instance_profile_name
  postgres_version          = var.postgres_version
  disk_gb                   = var.disk_gb

  spot          = var.spot
  idle_shutdown = var.idle_shutdown
  local_db      = !var.managed_db
  backups       = var.backups
  backup_bucket = var.backups ? var.backup_bucket : null
  backup_prefix = var.env_name
  db_endpoint   = module.data_store.db_endpoint
  db_secret_arn = module.data_store.db_secret_arn
}
