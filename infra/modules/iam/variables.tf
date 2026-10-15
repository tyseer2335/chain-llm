variable "name" {
  description = "Name prefix, e.g. prima-prod"
  type        = string
}

variable "models_bucket_arn" {
  description = "Shared models bucket (read-only)"
  type        = string
}

variable "results_bucket_arn" {
  description = "This environment's results bucket"
  type        = string
}

variable "backup_bucket_arn" {
  description = "Backup bucket; null for environments without backups"
  type        = string
  default     = null
}

variable "backup_prefix" {
  description = "Prefix inside the backup bucket this environment may use"
  type        = string
  default     = "prod"
}

variable "ghcr_token_parameter_arn" {
  description = "SSM parameter holding a read-only GHCR token for pulling the node image"
  type        = string
}

variable "db_secret_arn" {
  description = "Secrets Manager secret with the managed database credentials; null if none"
  type        = string
  default     = null
}
