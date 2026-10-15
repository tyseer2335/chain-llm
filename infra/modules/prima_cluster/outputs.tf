output "instance_ids" {
  description = "Instance IDs in rank order"
  value       = aws_instance.node[*].id
}

output "private_ips" {
  description = "Private IPs in rank order"
  value       = aws_instance.node[*].private_ip
}

output "nodes" {
  description = "Rank, name, instance ID and type per node"
  value = [for i, n in aws_instance.node : {
    rank      = i
    name      = var.nodes[i].name
    id        = n.id
    type      = n.instance_type
    ip        = n.private_ip
    lifecycle = var.spot ? "spot" : "on-demand"
  }]
}

output "ring" {
  description = "Ring wiring in rank order: each node's IP and the IP it sends to"
  value = [for r in range(local.world) : {
    rank = r
    ip   = local.ips[r]
    next = local.ips[(r + 1) % local.world]
  }]
}
