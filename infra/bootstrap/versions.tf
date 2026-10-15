terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # Starts with local state (the state bucket doesn't exist yet). After the first
  # apply, `./penv bootstrap-migrate` moves this state into the bucket it created.
}
