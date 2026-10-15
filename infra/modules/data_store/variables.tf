variable "name" {
  description = "Name prefix, e.g. prima-prod"
  type        = string
}

variable "account_id" {
  description = "AWS account ID, appended to bucket names to make them globally unique"
  type        = string
}

variable "managed_db" {
  description = "Create an RDS Postgres instance (prod). Dev uses a container instead."
  type        = bool
}

variable "versioned" {
  description = "Keep old versions of result objects"
  type        = bool
  default     = false
}

variable "force_destroy" {
  description = "Allow destroying the results bucket while it still has objects"
  type        = bool
  default     = true
}

variable "db_subnet_ids" {
  description = "Subnets for the RDS subnet group (two AZs)"
  type        = list(string)
  default     = []
}

variable "db_security_group_id" {
  description = "Security group for the database"
  type        = string
  default     = null
}

variable "postgres_version" {
  description = "Postgres major version; dev's container uses the same one"
  type        = string
  default     = "16"
}

variable "db_instance_class" {
  description = "RDS instance size"
  type        = string
  default     = "db.t4g.micro"
}
