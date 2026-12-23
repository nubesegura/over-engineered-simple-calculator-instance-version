# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "us-east-2" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_default_tags" {
    defaults = {
      tags = {
        "team-owner" = "team", "project-name" = "project", "app-name" = "app", "repo-name" = "over-engineered-simple-calculator-instance-version", "env-type" = "dev"
      }
    }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/mock" }
  }
  mock_resource "aws_lambda_function" {
    defaults = { arn = "arn:aws:lambda:us-east-2:111122223333:function:mock" }
  }
}

variables {
  context                   = "oecalc"
  region_code               = "useast2"
  env_type                  = "dev"
  permissions_boundary_name = "iamp-useast2-baseline-boundary-org"
  log_retention_days        = 14
  on_schedule               = "cron(0 8 * * ? *)"
  check_schedule            = "cron(15 8 * * ? *)"
  off_schedule              = "cron(0 22 * * ? *)"
  time_zone                 = "America/Panama"
  schedule_enabled          = false
  vpc_id                    = "vpc-00000000000000000"
  public_subnet_id          = "subnet-00000000000000000"
  private_route_table_id    = "rtb-00000000000000000"
  eip_allocation_id         = "eipalloc-00000000000000000"
  kms_key_arn               = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
  alert_topic_arn           = "arn:aws:sns:us-east-2:111122223333:mock"
  artifact                  = { bucket = "mock", key = "mock.zip", sha256_b64 = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=" }
}

run "names_and_schedules_off" {
  command = apply

  assert {
    condition = (
      output.function_name == "fnc-useast2-oecalc-instance-natswitch-dev" &&
      output.dead_letter_queue_name == "sqs-useast2-oecalc-instance-natswitch-dlq-dev" &&
      aws_scheduler_schedule.check.name == "evs-useast2-oecalc-instance-nat-check-dev"
    )
    error_message = "Names must equal the CloudFormation names."
  }

  assert {
    condition     = aws_scheduler_schedule.check.state == "DISABLED"
    error_message = "The check schedule must follow the enabled value of the other two."
  }
}
