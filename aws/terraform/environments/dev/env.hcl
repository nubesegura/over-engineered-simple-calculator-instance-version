# DEV environment configuration. Every environment difference lives here; units and common hold none. This tree is
# deployed to dev only (prod stays on CloudFormation). Values equal aws/cloudformation/parameters/dev-us-east-2.json;
# each later unit adds the values that it reads.
locals {
  env        = "dev"
  aws_region = "us-east-2"

  # --- Network ---
  # /24 registered in the IP plan, split in four /26 subnets.
  vpc_cidr = "10.51.0.0/24"
  # Regional bucket of the Amazon Linux 2023 package repositories, readable through the S3 endpoint.
  amazon_linux_repository_bucket_name = "al2023-repos-us-east-2-de612dc2"
}
