variable "region" {
  type    = string
  default = "us-east-1"
}

variable "nodes" {
  description = "Cluster profile (from infra/profiles/<name>.tfvars)"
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
  description = "Cluster profile name; ./penv passes the one it applies"
  type        = string
  default     = "custom"
}

variable "model" {
  description = "Model object key in the models bucket (from the profile)"
  type        = string
}

variable "model_url" {
  description = "Direct download URL for the model (from the profile); empty = models bucket"
  type        = string
  default     = ""
}

variable "spot" {
  description = "Spot instances (cheaper; ./penv up SPOT=0 for on-demand if spot is unavailable)"
  type        = bool
  default     = true
}

variable "image_repo" {
  type    = string
  default = "ghcr.io/uoft-csc490-f2026/prima-node"
}

variable "image_tag" {
  description = "Image tag to deploy; ./penv passes your current commit SHA"
  type        = string
}

variable "ghcr_user" {
  description = "GitHub user that owns the GHCR pull token"
  type        = string
}
