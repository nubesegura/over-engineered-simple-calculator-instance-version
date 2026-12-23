# DEV environment configuration. Every environment difference lives here; units and common hold none. This tree is
# deployed to dev only (prod stays on CloudFormation). Values equal aws/cloudformation/parameters/dev-us-east-2.json;
# each later unit adds the values that it reads.
locals {
  env        = "dev"
  aws_region = "us-east-2"

  # --- Account baseline (read, never created here) ---
  permissions_boundary_name = "iamp-useast2-baseline-boundary-org"

  log_retention_days = 14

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

  # --- NAT switch ---
  # One value for the three schedules: on, as in the CloudFormation version. The pipeline keeps them off only while the
  # first servers are created (TG_NAT_SCHEDULE_ENABLED=false) and turns them on in the same run.
  nat_schedule_enabled = get_env("TG_NAT_SCHEDULE_ENABLED", "true") != "false"
  nat_on_schedule      = "cron(0 8 * * ? *)"  # 08:00 on
  nat_check_schedule   = "cron(15 8 * * ? *)" # 08:15 check
  nat_off_schedule     = "cron(0 22 * * ? *)" # 22:00 off
  nat_time_zone        = "America/Panama"

  # --- Load balancer ---
  # Prod-only protection, off in dev; dev has no web ACL.
  alb_deletion_protection            = false
  alb_allow_internet_without_web_acl = true

  # --- Servers ---
  # Burst baseline of t4g.micro is 10 percent CPU; standard credit mode.
  instance_type      = "t4g.micro"
  asg_min_size       = 1
  asg_max_size       = 2
  cpu_target_percent = 10
}
