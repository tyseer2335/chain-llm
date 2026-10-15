output "vpc_id" {
  value = aws_vpc.this.id
}

output "node_subnet_id" {
  value = aws_subnet.nodes.id
}

output "node_subnet_cidr" {
  value = aws_subnet.nodes.cidr_block
}

output "db_subnet_ids" {
  value = aws_subnet.db[*].id
}

output "ring_security_group_id" {
  value = aws_security_group.ring.id
}

output "db_security_group_id" {
  value = aws_security_group.db.id
}
