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
  mock_data "aws_ssm_parameter" {
    defaults = { value = "ami-00000000000000000" }
  }
  mock_resource "aws_launch_template" {
    defaults = { id = "lt-00000000000000000", latest_version = 1 }
  }
  mock_resource "aws_iam_instance_profile" {
    defaults = { arn = "arn:aws:iam::111122223333:instance-profile/mock" }
  }
}

variables {
  context                   = "oecalc"
  region_code               = "useast2"
  env_type                  = "dev"
  permissions_boundary_name = "iamp-useast2-baseline-boundary-org"
  log_retention_days        = 14
  instance_type             = "t4g.micro"
  min_size                  = 1
  max_size                  = 2
  cpu_target_percent        = 10
  app_security_group_id     = "sg-00000000000000000"
  private_subnet_ids        = ["subnet-00000000000000000", "subnet-11111111111111111"]
  s3_endpoint_id            = "vpce-00000000000000000"
  dynamodb_endpoint_id      = "vpce-11111111111111111"
  kms_key_arn               = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
  history_table_name        = "tb-mock"
  history_table_arn         = "arn:aws:dynamodb:us-east-2:111122223333:table/tb-mock"
  event_bus_name            = "evb-mock"
  event_bus_arn             = "arn:aws:events:us-east-2:111122223333:event-bus/evb-mock"
  history_queue_url         = "https://sqs.us-east-2.amazonaws.com/111122223333/sqs-mock"
  history_queue_arn         = "arn:aws:sqs:us-east-2:111122223333:sqs-mock"
  events_dlq_arn            = "arn:aws:sqs:us-east-2:111122223333:sqs-mock-dlq"
  alerts_topic_arn          = "arn:aws:sns:us-east-2:111122223333:sns-mock"
  target_group_arn          = "arn:aws:elasticloadbalancing:us-east-2:111122223333:targetgroup/mock/0123456789abcdef"
  target_group_arn_suffix   = "targetgroup/mock/0123456789abcdef"
  load_balancer_arn_suffix  = "app/mock/0123456789abcdef"
  artifacts_bucket_name     = "mock-artifacts"
  bundle_key                = "over-engineered-simple-calculator-instance-version/dev/abc.tar.gz"
  bundle_sha256             = "0000000000000000000000000000000000000000000000000000000000000000"
  allowed_origin            = "https://app.example.invalid"
  cognito_user_pool_id      = "us-east-2_Example"
  cognito_app_client_id     = "abcdefghijklmnopqrstuvwxyz"
}

run "names_and_user_data" {
  command = apply

  assert {
    condition     = output.group_name == "asg-useast2-oecalc-instance-dev"
    error_message = "Names must equal the CloudFormation names."
  }

  # Rendered with the hook mode and both hooks; every placeholder filled and no shell expansion broken by the escaping.
  assert {
    condition = alltrue([for text in [
      "export SIGNAL_MODE='lifecycle'",
      "export LAUNCH_HOOK_NAME='asgh-useast2-oecalc-instance-launch-dev'",
      "export LIFECYCLE_HOOK_NAME='asgh-useast2-oecalc-instance-drain-dev'",
      "BUNDLE_BUCKET='mock-artifacts'",
      "s3://$BUNDLE_BUCKET/$BUNDLE_KEY",
      "[[ \"$BUNDLE_SHA256\" =~ ^[0-9a-f]{64}$ ]]",
    ] : strcontains(local.user_data, text)])
    error_message = "The user data was not rendered as expected."
  }

  assert {
    condition = (
      !strcontains(file("user-data.sh.tftpl"), "bckt-") &&
      !can(regex("AKIA[0-9A-Z]{16}|(?i)aws_secret_access_key|aws_session_token|password=", local.user_data))
    )
    error_message = "The user data holds no secret and the template names no bucket."
  }

  # The server role signals no stack, asks for no target health and completes the hooks of this group only.
  assert {
    condition = (
      !strcontains(aws_iam_role_policy.runtime.policy, "cloudformation:") &&
      !strcontains(aws_iam_role_policy.runtime.policy, "DescribeTargetHealth") &&
      strcontains(aws_iam_role_policy.runtime.policy, "autoScalingGroupName/asg-useast2-oecalc-instance-dev\"")
    )
    error_message = "The runtime policy is wider than accepted or names another group."
  }
}
