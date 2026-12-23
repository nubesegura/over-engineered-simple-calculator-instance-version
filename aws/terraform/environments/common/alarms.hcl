# The 16 dev alarms and the night mute rule. Applied last: every dimension comes from another unit.
locals {
  # Mocks in a plan only when the caller asks (review-only, destroy, local previews): a deploy never plans with them.
  # A destroy (TG_DESTROY) also applies its saved plan with them: a failed apply can leave a dependency half written.
  mock_apply    = get_env("TG_DESTROY", "false") == "true" ? ["apply"] : []
  mock_commands = get_env("TG_ALLOW_MOCKS", "false") == "true" ? concat(["init", "validate", "plan", "show"], local.mock_apply) : ["init", "validate"]
  env_vars      = read_terragrunt_config(find_in_parent_folders("env.hcl"))
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/alarms"
}

dependency "data" {
  config_path = "../data"
  mock_outputs = {
    alerts_topic_arn   = "arn:aws:sns:us-east-2:111122223333:sns-mock"
    history_table_name = "tb-mock"
    history_queue_name = "sqs-mock"
    history_dlq_name   = "sqs-mock-dlq"
    events_dlq_name    = "sqs-mock-events-dlq"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
  mock_outputs_merge_strategy_with_state  = "shallow"
}

dependency "nat-scheduler" {
  config_path = "../nat-scheduler"
  mock_outputs = {
    function_name          = "fnc-mock"
    dead_letter_queue_name = "sqs-mock-natswitch-dlq"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
  mock_outputs_merge_strategy_with_state  = "shallow"
}

dependency "edge" {
  config_path = "../edge"
  mock_outputs = {
    load_balancer_arn_suffix = "app/mock/0123456789abcdef"
    target_group_arn_suffix  = "targetgroup/mock/0123456789abcdef"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
  mock_outputs_merge_strategy_with_state  = "shallow"
}

dependency "compute" {
  config_path = "../compute"
  mock_outputs = {
    group_name         = "asg-mock"
    api_log_group_name = "lg-mock-api"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
  mock_outputs_merge_strategy_with_state  = "shallow"
}

inputs = {
  alerts_topic_arn         = dependency.data.outputs.alerts_topic_arn
  history_table_name       = dependency.data.outputs.history_table_name
  history_queue_name       = dependency.data.outputs.history_queue_name
  history_dlq_name         = dependency.data.outputs.history_dlq_name
  events_dlq_name          = dependency.data.outputs.events_dlq_name
  switch_function_name     = dependency.nat-scheduler.outputs.function_name
  switch_dlq_name          = dependency.nat-scheduler.outputs.dead_letter_queue_name
  load_balancer_arn_suffix = dependency.edge.outputs.load_balancer_arn_suffix
  target_group_arn_suffix  = dependency.edge.outputs.target_group_arn_suffix
  group_name               = dependency.compute.outputs.group_name
  api_log_group_name       = dependency.compute.outputs.api_log_group_name
  min_size                 = local.env_vars.locals.asg_min_size
  max_size                 = local.env_vars.locals.asg_max_size
}
