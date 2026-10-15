variable "name" {
  description = "Name prefix for every resource, e.g. prima-dev-alice"
  type        = string
}

variable "region" {
  description = "AWS region (for the S3 endpoint service name)"
  type        = string
}

variable "cidr" {
  description = "VPC CIDR block"
  type        = string
  default     = "10.42.0.0/16"
}

variable "data_port" {
  description = "prima.cpp data port base; rank r listens on data_port + r"
  type        = number
  default     = 9000
}

variable "signal_port" {
  description = "prima.cpp signal port base; rank r listens on signal_port + r"
  type        = number
  default     = 10000
}

variable "max_nodes" {
  description = "Highest number of ranks the security group should allow"
  type        = number
  default     = 16
}
