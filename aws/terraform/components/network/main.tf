# VPC, subnets, route tables, gateway endpoints, NAT Elastic IP, default security group with no rules and the security
# groups of the load balancer and the instances. The private default route and the NAT gateway belong to the NAT switch
# function, not to the state. No flow log: prod only, and this path is dev only.
data "aws_partition" "current" {}

data "aws_region" "current" {}

data "aws_caller_identity" "current" {}

locals {
  app_port   = 8443
  repository = "over-engineered-simple-calculator-instance-version"
  table_arn  = "arn:${data.aws_partition.current.partition}:dynamodb:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:table/tb-${var.region_code}-${var.context}-instance-history-${var.env_type}"
}

module "vpc" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/vpc?ref=v1.0.0"

  context                = var.context
  region_code            = var.region_code
  env_type               = var.env_type
  descriptor             = "instance"
  cidr_block             = var.vpc_cidr
  subnet_newbits         = 2
  public_subnet_netnums  = [0, 1]
  private_subnet_netnums = [2, 3]
  create_nat_eip         = true
}

# The block creates the S3 endpoint without a policy.
resource "aws_vpc_endpoint_policy" "s3" {
  vpc_endpoint_id = module.vpc.s3_endpoint_id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AmazonLinuxRepositories"
        Effect    = "Allow"
        Principal = "*"
        Action    = "s3:GetObject"
        Resource  = "arn:${data.aws_partition.current.partition}:s3:::${var.amazon_linux_repository_bucket_name}/*"
      },
      {
        Sid       = "ApplicationBundleOfThisEnvironment"
        Effect    = "Allow"
        Principal = "*"
        Action    = "s3:GetObject"
        Resource  = "arn:${data.aws_partition.current.partition}:s3:::${var.artifacts_bucket_name}/${local.repository}/${var.env_type}/*"
        Condition = { StringEquals = { "aws:PrincipalAccount" = data.aws_caller_identity.current.account_id } }
      },
    ]
  })
}

resource "aws_vpc_endpoint" "dynamodb" {
  vpc_id            = module.vpc.vpc_id
  service_name      = "com.amazonaws.${data.aws_region.current.region}.dynamodb"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [module.vpc.private_route_table_id]

  # The table name follows the name pattern: it is not read from the data unit.
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "HistoryTableOfThisEnvironment"
        Effect    = "Allow"
        Principal = "*"
        Action    = ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:Query"]
        Resource  = [local.table_arn, "${local.table_arn}/index/*"]
        Condition = { StringEquals = { "aws:PrincipalAccount" = data.aws_caller_identity.current.account_id } }
      },
    ]
  })

  tags = { Name = "vpce-${var.region_code}-${var.context}-instance-dynamodb-${var.env_type}" }
}

module "sg_alb" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/security-group?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "instance-alb"
  description = "Internet-facing load balancer of the instance backend (HTTPS in, instance port out)"
  vpc_id      = module.vpc.vpc_id

  ingress_rules = {
    https = {
      description = "HTTPS from the internet to the public load balancer"
      from_port   = 443
      to_port     = 443
      cidr_ipv4   = "0.0.0.0/0"
    }
  }

  egress_rules = {
    instances = {
      description                  = "Instance port to the instance security group only"
      from_port                    = local.app_port
      to_port                      = local.app_port
      referenced_security_group_id = module.sg_app.security_group_id
    }
  }
}

module "sg_app" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/security-group?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "instance-app"
  description = "Instances of the instance backend (API port from the load balancer, HTTPS out)"
  vpc_id      = module.vpc.vpc_id

  ingress_rules = {
    alb = {
      description                  = "API port from the load balancer security group only"
      from_port                    = local.app_port
      to_port                      = local.app_port
      referenced_security_group_id = module.sg_alb.security_group_id
    }
  }

  egress_rules = {
    https = {
      description = "HTTPS to AWS APIs and the token issuer keys through the NAT gateway and gateway endpoints"
      from_port   = 443
      to_port     = 443
      cidr_ipv4   = "0.0.0.0/0"
    }
  }
}
