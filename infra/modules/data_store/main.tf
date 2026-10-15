# Where an environment's benchmark data lives:
#   - results bucket: raw logs and run outputs (input to the Part 3 pipeline)
#   - managed Postgres (RDS) when managed_db = true (prod). Dev runs Postgres in a
#     container on node 0 instead (see prima_cluster), so it has no RDS here.
#
# The RDS master password is generated and stored by AWS Secrets Manager
# (manage_master_user_password), so it never appears in Terraform state or code.

resource "aws_s3_bucket" "results" {
  bucket        = "${var.name}-results-${var.account_id}"
  force_destroy = var.force_destroy
}

resource "aws_s3_bucket_public_access_block" "results" {
  bucket                  = aws_s3_bucket.results.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "results" {
  bucket = aws_s3_bucket.results.id
  versioning_configuration {
    status = var.versioned ? "Enabled" : "Suspended"
  }
}

resource "aws_db_subnet_group" "this" {
  count      = var.managed_db ? 1 : 0
  name       = var.name
  subnet_ids = var.db_subnet_ids
}

resource "aws_db_instance" "this" {
  count = var.managed_db ? 1 : 0

  identifier                  = var.name
  engine                      = "postgres"
  engine_version              = var.postgres_version
  instance_class              = var.db_instance_class
  allocated_storage           = 20
  storage_type                = "gp3"
  storage_encrypted           = true
  db_name                     = "prima"
  username                    = "prima"
  manage_master_user_password = true

  db_subnet_group_name   = aws_db_subnet_group.this[0].name
  vpc_security_group_ids = [var.db_security_group_id]
  publicly_accessible    = false
  multi_az               = false

  # Our own nightly pg_dump to the backup bucket is the recovery path (it survives
  # deleting the environment); RDS snapshots would be deleted with it.
  backup_retention_period = 1
  skip_final_snapshot     = true
  deletion_protection     = false
  apply_immediately       = true
}
