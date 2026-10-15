# Offline tests for a whole environment (mocked AWS; no credentials needed).
# Checks that dev and prod are built from the same profile and differ only in the
# cost/lifetime switches.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }
  mock_data "aws_availability_zones" {
    defaults = {
      names = ["us-east-1a", "us-east-1b", "us-east-1c"]
    }
  }
  mock_data "aws_ssm_parameter" {
    defaults = {
      value = "ami-0123456789abcdef0"
    }
  }
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{}"
    }
  }
  mock_resource "aws_db_instance" {
    defaults = {
      endpoint = "prima-prod.example.us-east-1.rds.amazonaws.com:5432"
      master_user_secret = [{
        secret_arn    = "arn:aws:secretsmanager:us-east-1:123456789012:secret:rds-db-abc"
        kms_key_id    = "alias/aws/secretsmanager"
        secret_status = "active"
      }]
    }
  }
}

variables {
  region        = "us-east-1"
  model         = "llama3-8b-q4_k_m.gguf"
  image         = "ghcr.io/example/prima-node:abc123"
  models_bucket = "prima-models-123456789012"
  backup_bucket = "prima-backups-123456789012"
  ghcr_user     = "example"
  nodes = [
    { name = "desktop", instance = "m7i.xlarge", ram_limit = "12g", cpus = 4, disk_mbps = 400, net_delay_ms = 3, net_mbit = 610 },
    { name = "laptop", instance = "m7i.large", ram_limit = "6g", cpus = 2, disk_mbps = 250, net_delay_ms = 5, net_mbit = 500 },
    { name = "phone", instance = "c7i.large", ram_limit = "3g", cpus = 2, disk_mbps = 120, net_delay_ms = 7, net_mbit = 320 },
  ]
}

run "dev_environment" {
  command = apply

  variables {
    env_name      = "dev-alice"
    spot          = true
    idle_shutdown = true
    managed_db    = false
    backups       = false
  }

  assert {
    condition     = length(output.nodes) == 3 && alltrue([for n in output.nodes : n.lifecycle == "spot"])
    error_message = "dev runs the full profile on spot instances"
  }

  assert {
    condition     = output.db_endpoint == null
    error_message = "dev has no RDS (Postgres runs in a container on node 0)"
  }

  assert {
    condition     = output.results_bucket == "prima-dev-alice-results-123456789012"
    error_message = "each environment gets its own, globally unique results bucket"
  }
}

run "prod_environment" {
  command = apply

  variables {
    env_name      = "prod"
    spot          = false
    idle_shutdown = false
    managed_db    = true
    backups       = true
  }

  assert {
    condition     = length(output.nodes) == 3 && alltrue([for n in output.nodes : n.lifecycle == "on-demand"])
    error_message = "prod runs the same profile on on-demand instances"
  }

  assert {
    condition     = output.db_endpoint != null
    error_message = "prod has a managed database"
  }
}

run "rejects_bad_env_name" {
  command = plan

  variables {
    env_name      = "Prod_Test"
    spot          = true
    idle_shutdown = true
    managed_db    = false
    backups       = false
  }

  expect_failures = [var.env_name]
}
