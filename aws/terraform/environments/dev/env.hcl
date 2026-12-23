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

  # --- Data ---
  kms_deletion_window_days     = 7
  event_archive_retention_days = 14
  # Prod-only protections of the history table, off in dev.
  table_point_in_time_recovery = false
  table_deletion_protection    = false
  table_contributor_insights   = false

  # --- Alerts ---
  # Environment only: GitHub secret SUPPORT_EMAIL in the workflows, untracked .env (sourced) in local runs.
  alert_email = get_env("SUPPORT_EMAIL", "")
}
