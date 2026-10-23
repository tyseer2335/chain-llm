variable "name" {
  description = "Environment name prefix, e.g. prima-dev-alice"
  type        = string
}

variable "region" {
  type = string
}

variable "nodes" {
  description = "Cluster profile: one entry per node, in rank order (rank 0 first)"
  type = list(object({
    name         = string
    instance     = string
    ram_limit    = string
    cpus         = number
    disk_mbps    = number
    net_delay_ms = number
    net_mbit     = number
  }))
}

variable "profile" {
  description = "Name of the cluster profile (infra/profiles/<name>.tfvars), recorded with each run"
  type        = string
  default     = "custom"
}

variable "max_nodes" {
  description = "Must match the network module's port range"
  type        = number
  default     = 16
}

variable "image" {
  description = "Full node image reference, e.g. ghcr.io/org/prima-node:<sha>"
  type        = string
}

variable "ghcr_user" {
  description = "GitHub user that owns the GHCR pull token"
  type        = string
}

variable "ghcr_token_parameter_name" {
  description = "SSM parameter name holding the GHCR pull token"
  type        = string
}

variable "models_bucket" {
  type = string
}

variable "model" {
  description = "Object key of the .gguf model in the models bucket (used when model_url is empty)"
  type        = string
}

variable "model_url" {
  description = "Direct download URL for the .gguf (e.g. Hugging Face); empty = fetch from the models bucket"
  type        = string
  default     = ""
}

variable "results_bucket" {
  type = string
}

variable "subnet_id" {
  type = string
}

variable "subnet_cidr" {
  type = string
}

variable "ring_security_group_id" {
  type = string
}

variable "instance_profile_name" {
  type = string
}

variable "spot" {
  description = "Use spot instances (dev). Idle or interrupted spot nodes terminate."
  type        = bool
}

variable "idle_shutdown" {
  description = "Install the idle-shutdown timer (dev)"
  type        = bool
}

variable "local_db" {
  description = "Run Postgres in a container on node 0 (dev)"
  type        = bool
}

variable "postgres_version" {
  type    = string
  default = "16"
}

variable "disk_gb" {
  description = "Root volume size per node (Docker data + models; room for several 8B models)"
  type        = number
  default     = 40
}

variable "backups" {
  description = "Nightly backups + restore-if-empty on node 0 (prod)"
  type        = bool
  default     = false
}

variable "backup_bucket" {
  type    = string
  default = null
}

variable "backup_prefix" {
  type    = string
  default = "prod"
}

variable "db_endpoint" {
  description = "Managed database host:port (prod)"
  type        = string
  default     = null
}

variable "db_secret_arn" {
  description = "Secrets Manager secret with the managed database credentials (prod)"
  type        = string
  default     = null
}
