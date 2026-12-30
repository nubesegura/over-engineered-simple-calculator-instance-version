# Public load balancer of the API, its HTTPS listener (everything goes to the instance target group; the application
# verifies the token) and the two parameters that publish its alias target.

# Published by the shared-resources repository (certificate) and the account add-ons (access log bucket). Both
# values hold the account id: `value` is sensitive, so plans do not print them.
data "aws_ssm_parameter" "certificate" {
  name = "/${var.context}/${var.env_type}/api-certificate-arn"
}

data "aws_ssm_parameter" "access_logs_bucket" {
  name = "/addons/org/elb-logs/bucket-name"
}

module "alb" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/alb?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "instance"

  vpc_id             = var.vpc_id
  subnet_ids         = var.public_subnet_ids
  security_group_ids = [var.alb_security_group_id]
  certificate_arn    = data.aws_ssm_parameter.certificate.value

  internet_facing                = true
  web_acl_arn                    = var.web_acl_arn
  allow_internet_without_web_acl = var.allow_internet_without_web_acl
  deletion_protection            = var.deletion_protection
  desync_mitigation_mode         = "defensive"

  access_logs_bucket = data.aws_ssm_parameter.access_logs_bucket.value
  access_logs_prefix = var.access_logs_prefix

  target_groups = {
    instance = {
      descriptor  = "instance"
      target_type = "instance"
      port        = 8443
      health_check = {
        path                = "/api/instance/v1/health"
        interval            = 10
        unhealthy_threshold = 2
      }
    }
  }
  default_target_group = "instance"
}

# Contract with shared-resources: names, type and values equal on every deploy path.
resource "aws_ssm_parameter" "dns_name" {
  name        = "/${var.context}/${var.env_type}/api-backends/instance/dns-name"
  type        = "String"
  tier        = "Standard"
  description = "DNS name of the instance backend load balancer (alias target)."
  value       = module.alb.dns_name
}

resource "aws_ssm_parameter" "hosted_zone_id" {
  name        = "/${var.context}/${var.env_type}/api-backends/instance/hosted-zone-id"
  type        = "String"
  tier        = "Standard"
  description = "Hosted zone id of the instance backend load balancer (alias target)."
  value       = module.alb.zone_id
}
