# NAT switch function, its schedules and its dead-letter queue. The NAT gateway is not in the state.
locals {
  # Mocks in a plan only when the caller asks (review-only, destroy, local previews): a deploy never plans with them.
  # A destroy (TG_DESTROY) also applies its saved plan with them: a failed apply can leave a dependency half written.
  mock_apply    = get_env("TG_DESTROY", "false") == "true" ? ["apply"] : []
  mock_commands = get_env("TG_ALLOW_MOCKS", "false") == "true" ? concat(["init", "validate", "plan", "show"], local.mock_apply) : ["init", "validate"]
  env_vars      = read_terragrunt_config(find_in_parent_folders("env.hcl"))

  # Function package, built and uploaded before the plan (zip of the `sam build` output of the switch function):
  #   TG_NAT_SCHEDULER_ZIP  absolute path of the zip
  #   TG_ARTIFACT_BUCKET    name read from SSM /addons/org/sam-artifacts/bucket-name
  # Upload it to the key below (the SHA-256 in hex of the zip) before applying. Not under <repository>/<env>/, which
  # the servers may read.
  zip    = get_env("TG_NAT_SCHEDULER_ZIP", "")
  bucket = get_env("TG_ARTIFACT_BUCKET", "")
  prefix = "over-engineered-simple-calculator-instance-version/sam/${local.env_vars.locals.env}/nat-scheduler"

  # Commands that never write the function accept placeholders; plan and apply stop without the real values.
  offline = contains(["init", "validate", "output", "show", "render", "destroy", "state"], get_terraform_command())
  missing = "set TG_NAT_SCHEDULER_ZIP and TG_ARTIFACT_BUCKET before plan or apply"
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/nat-scheduler"
}

dependency "network" {
  config_path = "../network"
  mock_outputs = {
    vpc_id                 = "vpc-00000000000000000"
    nat_public_subnet_id   = "subnet-00000000000000000"
    private_route_table_id = "rtb-00000000000000000"
    nat_eip_allocation_id  = "eipalloc-00000000000000000"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
  mock_outputs_merge_strategy_with_state  = "shallow"
}

dependency "data" {
  config_path = "../data"
  mock_outputs = {
    kms_key_arn      = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
    alerts_topic_arn = "arn:aws:sns:us-east-2:111122223333:mock-topic"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
  mock_outputs_merge_strategy_with_state  = "shallow"
}

inputs = {
  permissions_boundary_name = local.env_vars.locals.permissions_boundary_name
  log_retention_days        = local.env_vars.locals.log_retention_days
  on_schedule               = local.env_vars.locals.nat_on_schedule
  check_schedule            = local.env_vars.locals.nat_check_schedule
  off_schedule              = local.env_vars.locals.nat_off_schedule
  time_zone                 = local.env_vars.locals.nat_time_zone
  schedule_enabled          = local.env_vars.locals.nat_schedule_enabled

  vpc_id                 = dependency.network.outputs.vpc_id
  public_subnet_id       = dependency.network.outputs.nat_public_subnet_id
  private_route_table_id = dependency.network.outputs.private_route_table_id
  eip_allocation_id      = dependency.network.outputs.nat_eip_allocation_id
  kms_key_arn            = dependency.data.outputs.kms_key_arn
  alert_topic_arn        = dependency.data.outputs.alerts_topic_arn

  artifact = {
    bucket     = local.bucket != "" ? local.bucket : local.offline ? "placeholder-artifacts" : tonumber(local.missing)
    key        = local.zip != "" ? "${local.prefix}/${filesha256(local.zip)}.zip" : local.offline ? "placeholder.zip" : tonumber(local.missing)
    sha256_b64 = local.zip != "" ? filebase64sha256(local.zip) : local.offline ? base64sha256("placeholder") : tonumber(local.missing)
  }
}
