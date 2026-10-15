output "env_name" {
  value = module.env.env_name
}

output "nodes" {
  value = module.env.nodes
}

output "ring" {
  value = module.env.ring
}

output "results_bucket" {
  value = module.env.results_bucket
}

output "image" {
  value = module.env.image
}

output "settings" {
  value = module.env.settings
}

output "db_endpoint" {
  value = module.env.db_endpoint
}

output "instance_ids" {
  description = "Node instance IDs in rank order (used by ./penv status/run/ssh/prod-stop)"
  value       = module.env.instance_ids
}
