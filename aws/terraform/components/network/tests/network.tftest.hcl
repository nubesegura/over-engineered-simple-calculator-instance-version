# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "us-east-2" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_availability_zones" {
    defaults = { names = ["us-east-2a", "us-east-2b", "us-east-2c"] }
  }
}

variables {
  context                             = "oecalc"
  region_code                         = "useast2"
  env_type                            = "dev"
  vpc_cidr                            = "10.51.0.0/24"
  amazon_linux_repository_bucket_name = "example-repositories"
  artifacts_bucket_name               = "example-artifacts"
}

run "names_and_endpoint_policies" {
  command = apply

  assert {
    condition     = module.sg_alb.security_group_name == "sgp-useast2-oecalc-instance-alb-dev" && module.sg_app.security_group_name == "sgp-useast2-oecalc-instance-app-dev"
    error_message = "Security group names must equal the CloudFormation names."
  }

  assert {
    condition = (
      [for s in jsondecode(aws_vpc_endpoint_policy.s3.policy).Statement : s.Resource] ==
      ["arn:aws:s3:::example-repositories/*", "arn:aws:s3:::example-artifacts/over-engineered-simple-calculator-instance-version/dev/*"]
    )
    error_message = "The S3 endpoint must allow only the package repositories and the bundle prefix of this environment."
  }

  assert {
    condition = (
      jsondecode(aws_vpc_endpoint.dynamodb.policy).Statement[0].Resource[0] ==
      "arn:aws:dynamodb:us-east-2:111122223333:table/tb-useast2-oecalc-instance-history-dev"
    )
    error_message = "The DynamoDB endpoint must allow only the history table."
  }
}
