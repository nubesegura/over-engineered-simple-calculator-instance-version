# Data key, history table, event bus with archive and rules, queues and the alerts topic with its e-mail subscription.
locals {
  env_vars = read_terragrunt_config(find_in_parent_folders("env.hcl"))
  email    = local.env_vars.locals.alert_email

  # Commands that never check the variable accept a placeholder; plan, apply and destroy stop without the real value.
  offline = contains(["init", "validate", "output", "show", "render", "state"], get_terraform_command())
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/data"
}

inputs = {
  kms_deletion_window_days     = local.env_vars.locals.kms_deletion_window_days
  event_archive_retention_days = local.env_vars.locals.event_archive_retention_days
  table_point_in_time_recovery = local.env_vars.locals.table_point_in_time_recovery
  table_deletion_protection    = local.env_vars.locals.table_deletion_protection
  table_contributor_insights   = local.env_vars.locals.table_contributor_insights
  alert_email                  = local.email != "" ? local.email : local.offline ? "alerts@example.invalid" : tonumber("set SUPPORT_EMAIL before plan, apply or destroy")
}
