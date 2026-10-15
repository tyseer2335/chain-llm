# Instance role for one environment's nodes. Least privilege:
#   - SSM Session Manager (how people reach nodes; no SSH keys or open port 22)
#   - read the shared models bucket
#   - read/write this environment's results bucket only
#   - write the backup bucket (prod only) and read it (restore)
#   - read the GHCR pull-token parameter

data "aws_iam_policy_document" "assume_ec2" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "node" {
  name               = "${var.name}-node"
  assume_role_policy = data.aws_iam_policy_document.assume_ec2.json
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.node.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "node" {
  statement {
    sid       = "ReadModels"
    actions   = ["s3:GetObject", "s3:ListBucket"]
    resources = [var.models_bucket_arn, "${var.models_bucket_arn}/*"]
  }

  statement {
    sid       = "ReadWriteOwnResults"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"]
    resources = [var.results_bucket_arn, "${var.results_bucket_arn}/*"]
  }

  dynamic "statement" {
    for_each = var.backup_bucket_arn == null ? [] : [var.backup_bucket_arn]
    content {
      sid       = "BackupAndRestore"
      actions   = ["s3:GetObject", "s3:PutObject", "s3:ListBucket"]
      resources = [statement.value, "${statement.value}/${var.backup_prefix}/*"]
    }
  }

  statement {
    sid       = "ReadImagePullToken"
    actions   = ["ssm:GetParameter"]
    resources = [var.ghcr_token_parameter_arn]
  }

  dynamic "statement" {
    for_each = var.db_secret_arn == null ? [] : [var.db_secret_arn]
    content {
      sid       = "ReadDatabaseCredentials"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = [statement.value]
    }
  }
}

resource "aws_iam_role_policy" "node" {
  name   = "${var.name}-node"
  role   = aws_iam_role.node.id
  policy = data.aws_iam_policy_document.node.json
}

resource "aws_iam_instance_profile" "node" {
  name = "${var.name}-node"
  role = aws_iam_role.node.name
}
