# The ring: one EC2 instance per node in the cluster profile.
#
# Rank r gets a fixed private IP (host 10 + r of the node subnet), so every node's
# "next" and "master" addresses are known at plan time without a dependency cycle.
# Boot (user-data) installs Docker, pulls the node image, copies the host scripts out
# of it, writes /etc/prima/node.env and fetches the model. The image tag is part of
# user-data, so deploying a new image replaces the nodes (immutable infrastructure).

data "aws_ssm_parameter" "ubuntu_ami" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

locals {
  postgres_image = "postgres:${var.postgres_version}"
  model_file     = basename(var.model_url != "" ? var.model_url : var.model)
  world          = length(var.nodes)
  ips            = [for r in range(local.world) : cidrhost(var.subnet_cidr, 10 + r)]
}

resource "aws_instance" "node" {
  count = local.world

  ami                  = data.aws_ssm_parameter.ubuntu_ami.value
  instance_type        = var.nodes[count.index].instance
  subnet_id            = var.subnet_id
  private_ip           = local.ips[count.index]
  iam_instance_profile = var.instance_profile_name

  vpc_security_group_ids = [var.ring_security_group_id]

  # One-time spot instances always terminate when shut down (AWS doesn't allow setting
  # this on spot), so idle dev nodes leave no disk behind and `./penv up` recreates
  # them. On-demand (prod) nodes stop and keep their disk.
  instance_initiated_shutdown_behavior = var.spot ? null : "stop"

  dynamic "instance_market_options" {
    for_each = var.spot ? [1] : []
    content {
      market_type = "spot"
      spot_options {
        spot_instance_type             = "one-time"
        instance_interruption_behavior = "terminate"
      }
    }
  }

  # One volume holds Docker's data and the models, so the disk limit and the
  # profiler's fio probe both apply to it.
  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.disk_gb
    throughput            = max(125, var.nodes[count.index].disk_mbps)
    delete_on_termination = true
    encrypted             = true
  }

  metadata_options {
    http_tokens = "required"
  }

  user_data_replace_on_change = true
  user_data = templatefile("${path.module}/user-data.sh.tftpl", {
    region         = var.region
    image          = var.image
    ghcr_user      = var.ghcr_user
    ghcr_token_ssm = var.ghcr_token_parameter_name
    models_bucket  = var.models_bucket
    model          = var.model
    model_url      = var.model_url
    model_file     = local.model_file
    idle_shutdown  = var.idle_shutdown
    local_db       = var.local_db && count.index == 0
    backups        = var.backups && count.index == 0
    pipeline       = count.index == 0
    cluster_json   = jsonencode({ profile = var.profile, nodes = var.nodes })
    node_env = {
      PRIMA_REGION         = var.region
      PRIMA_POSTGRES_IMAGE = local.postgres_image
      PRIMA_ENV            = var.name
      PRIMA_PROFILE        = var.profile
      PRIMA_IMAGE          = var.image
      PRIMA_RANK           = count.index
      PRIMA_WORLD          = local.world
      PRIMA_MASTER         = local.ips[0]
      PRIMA_NEXT           = local.ips[(count.index + 1) % local.world]
      PRIMA_MODEL_DIR      = "/var/lib/prima/models"
      PRIMA_MODEL          = "/models/${local.model_file}"
      PRIMA_RESULTS_BUCKET = var.results_bucket
      NODE_NAME            = var.nodes[count.index].name
      NODE_RAM             = var.nodes[count.index].ram_limit
      NODE_CPUS            = var.nodes[count.index].cpus
      NODE_DISK_MBPS       = var.nodes[count.index].disk_mbps
      NODE_NET_DELAY_MS    = var.nodes[count.index].net_delay_ms
      NODE_NET_MBIT        = var.nodes[count.index].net_mbit
      NODE_RING_CIDR       = var.subnet_cidr
      # Used by backup.sh / restore.sh on prod node 0; empty elsewhere
      PRIMA_DB_HOST       = var.backups ? var.db_endpoint : ""
      PRIMA_DB_SECRET_ARN = var.backups ? var.db_secret_arn : ""
      PRIMA_BACKUP_BUCKET = var.backups ? var.backup_bucket : ""
      PRIMA_BACKUP_PREFIX = var.backup_prefix
    }
  })

  tags = {
    Name      = "${var.name}-node${count.index}-${var.nodes[count.index].name}"
    PrimaRank = count.index
  }

  lifecycle {
    precondition {
      condition     = local.world >= 2 && local.world <= var.max_nodes
      error_message = "A cluster needs between 2 and ${var.max_nodes} nodes."
    }
    precondition {
      condition     = !var.backups || (var.db_endpoint != null && var.db_secret_arn != null && var.backup_bucket != null)
      error_message = "backups = true needs db_endpoint, db_secret_arn and backup_bucket."
    }
  }
}
