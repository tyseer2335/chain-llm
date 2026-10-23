variable "env_name" {
  description = "Environment name: prod, or dev-<person>"
  type        = string

  validation {
    condition     = can(regex("^(prod|dev-[a-z0-9-]{1,20})$", var.env_name))
    error_message = "env_name must be \"prod\" or \"dev-<name>\" (lowercase letters, digits, dashes)."
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "vpc_cidr" {
  type    = string
  default = "10.42.0.0/16"
}

# --- cluster profile (identical for dev and prod) ---

variable "nodes" {
  description = "Cluster profile: one entry per node, rank 0 first (see infra/profiles)"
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
  description = "Name of the cluster profile, recorded with each run"
  type        = string
  default     = "custom"
}

variable "model" {
  description = "Object key of the .gguf model in the models bucket"
  type        = string
}

variable "model_url" {
  description = "Direct download URL for the model; empty = models bucket"
  type        = string
  default     = ""
}

variable "image" {
  description = "Node image, e.g. ghcr.io/uoft-csc490-f2026/prima-node:<sha>"
  type        = string
}

variable "disk_gb" {
  type    = number
  default = 40
}

variable "postgres_version" {
  type    = string
  default = "16"
}

# --- shared resources from bootstrap ---

variable "models_bucket" {
  type = string
}

variable "backup_bucket" {
  type = string
}

variable "ghcr_user" {
  type = string
}

variable "ghcr_token_parameter_name" {
  type    = string
  default = "/prima/ghcr-pull-token"
}

# --- the only dev/prod differences ---

variable "spot" {
  type = bool
}

variable "idle_shutdown" {
  type = bool
}

variable "managed_db" {
  type = bool
}

variable "backups" {
  type = bool
}
