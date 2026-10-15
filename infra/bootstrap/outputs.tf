output "state_bucket" {
  value = aws_s3_bucket.this["state"].bucket
}

output "models_bucket" {
  value = aws_s3_bucket.this["models"].bucket
}

output "backup_bucket" {
  value = aws_s3_bucket.this["backups"].bucket
}

output "ci_role_arns" {
  description = "Set as GitHub repo variables AWS_PLAN_ROLE_ARN / AWS_DEPLOY_ROLE_ARN"
  value       = { for k, r in aws_iam_role.github : k => r.arn }
}

output "team_role_arn" {
  description = "Role teammates assume for prod (./penv prod-access); null until team_account_ids is set"
  value       = length(aws_iam_role.team) > 0 ? aws_iam_role.team[0].arn : null
}
