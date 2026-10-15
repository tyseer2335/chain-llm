variable "region" {
  type    = string
  default = "us-east-1"
}

variable "github_repo" {
  description = "owner/repo allowed to assume the CI roles"
  type        = string
  default     = "UofT-CSC490-F2026/prima-batched"
}

variable "github_owner_id" {
  description = "Numeric ID of the repo owner (gh api repos/<owner>/<repo> -q .owner.id); used by GitHub's immutable OIDC subjects"
  type        = string
  default     = "312194999"
}

variable "github_repo_id" {
  description = "Numeric ID of the repo (gh api repos/<owner>/<repo> -q .id)"
  type        = string
  default     = "1412027435"
}

variable "ghcr_token_parameter_name" {
  type    = string
  default = "/prima/ghcr-pull-token"
}

variable "monthly_budget_usd" {
  description = "Monthly spend that triggers alerts (50/80/100%)"
  type        = number
  default     = 100
}

variable "budget_emails" {
  description = "Who gets budget alerts"
  type        = list(string)
  default     = []
}

# Course-provided AWS accounts (e.g. AWS Academy) may block these; turn off if so.
variable "enable_budget" {
  type    = bool
  default = true
}

variable "enable_github_oidc" {
  type    = bool
  default = true
}

variable "team_account_ids" {
  description = "Teammates' AWS account IDs allowed to assume the prima-team role (prod account only)"
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.team_account_ids : can(regex("^[0-9]{12}$", id))])
    error_message = "Each team account ID must be 12 digits."
  }
}
