# Load balancer with its HTTPS listener, the instance target group and the published alias target.
locals {
  # Mocks in a plan only when the caller asks (review-only, destroy, local previews): a deploy never plans with them.
  # A destroy (TG_DESTROY) also applies its saved plan with them: a failed apply can leave a dependency half written.
  mock_apply    = get_env("TG_DESTROY", "false") == "true" ? ["apply"] : []
  mock_commands = get_env("TG_ALLOW_MOCKS", "false") == "true" ? concat(["init", "validate", "plan", "show"], local.mock_apply) : ["init", "validate"]
  env_vars      = read_terragrunt_config(find_in_parent_folders("env.hcl"))
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/edge"
}

dependency "network" {
  config_path = "../network"
  mock_outputs = {
    vpc_id                = "vpc-00000000000000000"
    public_subnet_ids     = ["subnet-00000000000000000", "subnet-11111111111111111"]
    alb_security_group_id = "sg-00000000000000000"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
  mock_outputs_merge_strategy_with_state  = "shallow"
}

inputs = {
  vpc_id                = dependency.network.outputs.vpc_id
  public_subnet_ids     = dependency.network.outputs.public_subnet_ids
  alb_security_group_id = dependency.network.outputs.alb_security_group_id

  access_logs_prefix             = "over-engineered-simple-calculator-instance-version/${local.env_vars.locals.env}"
  deletion_protection            = local.env_vars.locals.alb_deletion_protection
  allow_internet_without_web_acl = local.env_vars.locals.alb_allow_internet_without_web_acl
}
