output "env_name" {
  value = var.env_name
}

output "nodes" {
  description = "Rank, name, instance ID, type, IP and pricing per node"
  value       = module.cluster.nodes
}

output "instance_ids" {
  value = module.cluster.instance_ids
}

output "results_bucket" {
  value = module.data_store.results_bucket
}

output "db_endpoint" {
  description = "RDS endpoint (prod) or null (dev: Postgres container on node 0, localhost:5432)"
  value       = module.data_store.db_endpoint
}

output "image" {
  value = var.image
}

output "ring" {
  value = module.cluster.ring
}

output "settings" {
  description = "The dev/prod switches this environment was built with"
  value = {
    spot          = var.spot
    idle_shutdown = var.idle_shutdown
    managed_db    = var.managed_db
    backups       = var.backups
  }
}
