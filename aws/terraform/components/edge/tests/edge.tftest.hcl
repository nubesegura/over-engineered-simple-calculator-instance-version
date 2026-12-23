# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {
  mock_data "aws_ssm_parameter" {
    defaults = { value = "mock-value" }
  }
  mock_resource "aws_lb" {
    defaults = { arn = "arn:aws:elasticloadbalancing:us-east-2:111122223333:loadbalancer/app/mock/0123456789abcdef" }
  }
  mock_resource "aws_lb_target_group" {
    defaults = { arn = "arn:aws:elasticloadbalancing:us-east-2:111122223333:targetgroup/mock/0123456789abcdef" }
  }
}

override_data {
  target = data.aws_ssm_parameter.certificate
  values = { value = "arn:aws:acm:us-east-2:111122223333:certificate/00000000-0000-0000-0000-000000000000" }
}

variables {
  context                        = "oecalc"
  region_code                    = "useast2"
  env_type                       = "dev"
  vpc_id                         = "vpc-00000000000000000"
  public_subnet_ids              = ["subnet-00000000000000000", "subnet-11111111111111111"]
  alb_security_group_id          = "sg-00000000000000000"
  access_logs_prefix             = "over-engineered-simple-calculator-instance-version/dev"
  allow_internet_without_web_acl = true
  deletion_protection            = false
}

run "parameters_of_the_contract" {
  command = apply

  assert {
    condition = (
      aws_ssm_parameter.dns_name.name == "/oecalc/dev/api-backends/instance/dns-name" &&
      aws_ssm_parameter.hosted_zone_id.name == "/oecalc/dev/api-backends/instance/hosted-zone-id"
    )
    error_message = "shared-resources reads these two parameter names."
  }
}
