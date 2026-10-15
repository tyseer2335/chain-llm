output "results_bucket" {
  value = aws_s3_bucket.results.bucket
}

output "results_bucket_arn" {
  value = aws_s3_bucket.results.arn
}

output "db_endpoint" {
  description = "host:port of the managed database; null when managed_db = false"
  value       = var.managed_db ? aws_db_instance.this[0].endpoint : null
}

output "db_secret_arn" {
  description = "Secrets Manager secret with the database credentials; null when managed_db = false"
  value       = var.managed_db ? aws_db_instance.this[0].master_user_secret[0].secret_arn : null
}
