# One VPC per environment.
#
# Nodes live in a public subnet so they can pull images and reach SSM without a NAT
# gateway (~$32/month), but the security group allows no inbound traffic from the
# internet: only ring traffic between members of the same group. S3 goes through a
# free gateway endpoint. A second subnet in another AZ exists only because RDS
# requires a subnet group spanning two AZs.

data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  azs = slice(data.aws_availability_zones.available.names, 0, 2)
}

resource "aws_vpc" "this" {
  cidr_block           = var.cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = var.name }
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = var.name }
}

resource "aws_subnet" "nodes" {
  vpc_id                  = aws_vpc.this.id
  cidr_block              = cidrsubnet(var.cidr, 8, 1)
  availability_zone       = local.azs[0]
  map_public_ip_on_launch = true
  tags                    = { Name = "${var.name}-nodes" }
}

resource "aws_subnet" "db" {
  count             = 2
  vpc_id            = aws_vpc.this.id
  cidr_block        = cidrsubnet(var.cidr, 8, 10 + count.index)
  availability_zone = local.azs[count.index]
  tags              = { Name = "${var.name}-db-${count.index}" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${var.name}-public" }

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
}

resource "aws_route_table_association" "nodes" {
  subnet_id      = aws_subnet.nodes.id
  route_table_id = aws_route_table.public.id
}

resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${var.region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.public.id]
  tags              = { Name = "${var.name}-s3" }
}

resource "aws_security_group" "ring" {
  name        = "${var.name}-ring"
  description = "prima.cpp ring traffic between nodes of this environment only"
  vpc_id      = aws_vpc.this.id
  tags        = { Name = "${var.name}-ring" }
}

resource "aws_vpc_security_group_ingress_rule" "ring" {
  for_each = {
    data   = var.data_port
    signal = var.signal_port
  }

  security_group_id            = aws_security_group.ring.id
  referenced_security_group_id = aws_security_group.ring.id
  ip_protocol                  = "tcp"
  from_port                    = each.value
  to_port                      = each.value + var.max_nodes - 1
  description                  = "prima ${each.key} ports (base + rank)"
}

resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.ring.id
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
  description       = "image pulls, SSM, S3"
}

resource "aws_security_group" "db" {
  name        = "${var.name}-db"
  description = "Postgres, reachable only from nodes of this environment"
  vpc_id      = aws_vpc.this.id
  tags        = { Name = "${var.name}-db" }
}

resource "aws_vpc_security_group_ingress_rule" "db_from_nodes" {
  security_group_id            = aws_security_group.db.id
  referenced_security_group_id = aws_security_group.ring.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  description                  = "Postgres from nodes"
}
