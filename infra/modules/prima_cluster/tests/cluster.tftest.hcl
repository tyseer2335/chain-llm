# Offline tests for the node cluster (mocked AWS; no credentials needed).
#   terraform -chdir=infra/modules/prima_cluster init -backend=false && terraform -chdir=infra/modules/prima_cluster test

mock_provider "aws" {
  mock_data "aws_ssm_parameter" {
    defaults = {
      value = "ami-0123456789abcdef0"
    }
  }
}

variables {
  name                      = "prima-test"
  region                    = "us-east-1"
  image                     = "ghcr.io/example/prima-node:abc123"
  ghcr_user                 = "example"
  ghcr_token_parameter_name = "/prima/ghcr-pull-token"
  models_bucket             = "prima-models"
  model                     = "llama3-8b-q4_k_m.gguf"
  results_bucket            = "prima-test-results"
  subnet_id                 = "subnet-123"
  subnet_cidr               = "10.42.1.0/24"
  ring_security_group_id    = "sg-123"
  instance_profile_name     = "prima-test-node"
  nodes = [
    { name = "desktop", instance = "m7i.xlarge", ram_limit = "12g", cpus = 4, disk_mbps = 400, net_delay_ms = 3, net_mbit = 610 },
    { name = "laptop", instance = "m7i.large", ram_limit = "6g", cpus = 2, disk_mbps = 250, net_delay_ms = 5, net_mbit = 500 },
    { name = "phone", instance = "c7i.large", ram_limit = "3g", cpus = 2, disk_mbps = 120, net_delay_ms = 7, net_mbit = 320 },
  ]
}

run "dev_cluster" {
  command = apply

  variables {
    spot          = true
    idle_shutdown = true
    local_db      = true
  }

  assert {
    condition     = length(aws_instance.node) == 3
    error_message = "one instance per node in the profile"
  }

  assert {
    condition     = [for n in aws_instance.node : n.instance_type] == ["m7i.xlarge", "m7i.large", "c7i.large"]
    error_message = "instance types follow the profile, in rank order"
  }

  assert {
    condition     = alltrue([for n in aws_instance.node : n.instance_market_options[0].market_type == "spot"])
    error_message = "dev nodes are spot instances"
  }

  assert {
    condition     = alltrue([for n in aws_instance.node : n.instance_market_options[0].spot_options[0].spot_instance_type == "one-time"])
    error_message = "dev spot nodes are one-time, so shutting down terminates them (no disk left behind)"
  }

  assert {
    condition     = [for r in output.ring : r.ip] == ["10.42.1.10", "10.42.1.11", "10.42.1.12"]
    error_message = "rank r gets host 10 + r of the subnet"
  }

  assert {
    condition     = [for r in output.ring : r.next] == ["10.42.1.11", "10.42.1.12", "10.42.1.10"]
    error_message = "each rank sends to the next, and the last wraps to rank 0"
  }

  assert {
    condition     = [for n in aws_instance.node : n.root_block_device[0].throughput] == [400, 250, 125]
    error_message = "EBS throughput covers each node's disk limit (gp3 minimum 125 MB/s)"
  }
}

run "prod_cluster" {
  command = apply

  variables {
    spot          = false
    idle_shutdown = false
    local_db      = false
    backups       = true
    backup_bucket = "prima-backups"
    db_endpoint   = "prima-prod.example.us-east-1.rds.amazonaws.com:5432"
    db_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:rds-db-abc"
  }

  assert {
    condition     = alltrue([for n in aws_instance.node : length(n.instance_market_options) == 0])
    error_message = "prod nodes are on-demand"
  }

  assert {
    condition     = alltrue([for n in aws_instance.node : n.instance_initiated_shutdown_behavior == "stop"])
    error_message = "prod nodes stop (keep their disk) on shutdown"
  }

  assert {
    condition     = [for n in aws_instance.node : strcontains(n.user_data, "prima-pipeline.timer")] == [true, false, false]
    error_message = "only node 0 (next to the database) runs the data pipeline"
  }

  assert {
    condition     = strcontains(aws_instance.node[0].user_data, "restore.sh\n") && strcontains(aws_instance.node[0].user_data, "/opt/prima/pipeline/run.sh ||")
    error_message = "node 0 restores the database before the pipeline first runs"
  }

  assert {
    condition     = alltrue([for n in aws_instance.node : strcontains(n.user_data, "\"profile\":\"custom\"") && strcontains(n.user_data, "\"name\":\"phone\"")])
    error_message = "every node records the cluster profile (/etc/prima/cluster.json) for run metadata"
  }
}

run "backups_need_a_database" {
  command = plan

  variables {
    spot          = false
    idle_shutdown = false
    local_db      = false
    backups       = true
  }

  expect_failures = [aws_instance.node]
}

run "ring_needs_two_nodes" {
  command = plan

  variables {
    spot          = true
    idle_shutdown = true
    local_db      = true
    nodes = [
      { name = "solo", instance = "m7i.large", ram_limit = "6g", cpus = 2, disk_mbps = 250, net_delay_ms = 5, net_mbit = 500 },
    ]
  }

  expect_failures = [aws_instance.node]
}
