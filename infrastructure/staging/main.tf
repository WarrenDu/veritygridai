variable "config" {
  type = object({
    account_id         = string
    ami_id             = string
    availability_zone  = string
    enable_ecr         = bool
    enable_github_oidc = bool
  })
}

locals {
  name = "veritygrid-staging"
}

resource "aws_vpc" "this" {
  cidr_block           = "10.84.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
}

resource "aws_subnet" "host" {
  vpc_id                  = aws_vpc.this.id
  availability_zone       = var.config.availability_zone
  cidr_block              = "10.84.1.0/24"
  map_public_ip_on_launch = false
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
}

resource "aws_route_table" "outbound" {
  vpc_id = aws_vpc.this.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
}

resource "aws_route_table_association" "host" {
  subnet_id      = aws_subnet.host.id
  route_table_id = aws_route_table.outbound.id
}

resource "aws_security_group" "host" {
  name_prefix = local.name
  vpc_id      = aws_vpc.this.id
  description = "No inbound connections. Outbound TLS for SSM and image pulls."
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.host.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

# Populate this outside Terraform. Never put the value in state or user data.
resource "aws_secretsmanager_secret" "runtime" {
  name_prefix             = local.name
  recovery_window_in_days = 7
}

resource "aws_ecr_repository" "images" {
  count                = var.config.enable_ecr ? 1 : 0
  name                 = local.name
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_iam_role" "host" {
  name_prefix = local.name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "ec2.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "runtime" {
  role = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      { Effect = "Allow", Action = ["secretsmanager:GetSecretValue"], Resource = aws_secretsmanager_secret.runtime.arn },
      {
        Effect   = "Allow"
        Action   = ["ssm:UpdateInstanceInformation", "ssmmessages:CreateControlChannel", "ssmmessages:CreateDataChannel", "ssmmessages:OpenControlChannel", "ssmmessages:OpenDataChannel"]
        Resource = "*"
      }
      ], var.config.enable_ecr ? [
      { Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = "*" },
      { Effect = "Allow", Action = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"], Resource = aws_ecr_repository.images[0].arn }
    ] : [])
  })
}

resource "aws_iam_instance_profile" "host" {
  role = aws_iam_role.host.name
}

resource "aws_instance" "host" {
  ami                         = var.config.ami_id
  instance_type               = "t3.medium"
  iam_instance_profile        = aws_iam_instance_profile.host.name
  subnet_id                   = aws_subnet.host.id
  vpc_security_group_ids      = [aws_security_group.host.id]
  associate_public_ip_address = true
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  credit_specification {
    cpu_credits = "standard"
  }
  root_block_device {
    volume_type = "gp3"
    volume_size = 20
    encrypted   = true
  }
  tags       = { Name = local.name }
  depends_on = [aws_route_table_association.host, aws_iam_role_policy.runtime, aws_vpc_security_group_egress_rule.https]
}

resource "aws_ebs_volume" "data" {
  availability_zone = var.config.availability_zone
  type              = "gp3"
  size              = 20
  encrypted         = true
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_volume_attachment" "data" {
  device_name = "/dev/sdf"
  volume_id   = aws_ebs_volume.data.id
  instance_id = aws_instance.host.id
}

resource "aws_cloudwatch_metric_alarm" "status" {
  alarm_name          = "${local.name}-status"
  namespace           = "AWS/EC2"
  metric_name         = "StatusCheckFailed"
  dimensions          = { InstanceId = aws_instance.host.id }
  period              = 300
  statistic           = "Maximum"
  evaluation_periods  = 2
  comparison_operator = "GreaterThanOrEqualToThreshold"
  threshold           = 1
  treat_missing_data  = "breaching"
}
