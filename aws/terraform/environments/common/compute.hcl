# Instance role, log groups, launch template, Auto Scaling group and the two default-bus rules.
locals {
  # Mocks in a plan only when the caller asks (review-only, destroy, local previews): a deploy never plans with them.
  # A destroy (TG_DESTROY) also applies its saved plan with them: a failed apply can leave a dependency half written.
  mock_apply    = get_env("TG_DESTROY", "false") == "true" ? ["apply"] : []
  mock_commands = get_env("TG_ALLOW_MOCKS", "false") == "true" ? concat(["init", "validate", "plan", "show"], local.mock_apply) : ["init", "validate"]
  env_vars      = read_terragrunt_config(find_in_parent_folders("env.hcl"))

  # Deploy-time values, set by the pipeline or the shell of a local run:
  #   TG_ARTIFACT_BUCKET                 name read from SSM /addons/org/sam-artifacts/bucket-name
  #   TG_BUNDLE_KEY, TG_BUNDLE_SHA256    as printed by aws/scripts/build_bundle.sh, after the upload
  #   ALLOWED_ORIGIN, COGNITO_USER_POOL_ID, COGNITO_APP_CLIENT_ID    GitHub environment variables
  bucket        = get_env("TG_ARTIFACT_BUCKET", "")
  bundle_key    = get_env("TG_BUNDLE_KEY", "")
  bundle_sha256 = get_env("TG_BUNDLE_SHA256", "")
  origin        = get_env("ALLOWED_ORIGIN", "")
  user_pool_id  = get_env("COGNITO_USER_POOL_ID", "")
  app_client_id = get_env("COGNITO_APP_CLIENT_ID", "")

  # Commands that never write accept placeholders; plan and apply stop without the real values.
  offline = contains(["init", "validate", "output", "show", "render", "destroy", "state"], get_terraform_command())
  missing = "set TG_ARTIFACT_BUCKET, TG_BUNDLE_KEY, TG_BUNDLE_SHA256, ALLOWED_ORIGIN, COGNITO_USER_POOL_ID and COGNITO_APP_CLIENT_ID before plan or apply"
}

terraform {
  source = "${get_repo_root()}/aws/terraform//components/compute"
}

# Apply order only: the NAT switch exists before the first server, which needs the outbound path.
dependencies {
  paths = ["../nat-scheduler"]
}

dependency "network" {
  config_path = "../network"
  mock_outputs = {
    private_subnet_ids    = ["subnet-00000000000000000", "subnet-11111111111111111"]
    app_security_group_id = "sg-00000000000000000"
    s3_endpoint_id        = "vpce-00000000000000000"
    dynamodb_endpoint_id  = "vpce-11111111111111111"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
  mock_outputs_merge_strategy_with_state  = "shallow"
}

dependency "data" {
  config_path = "../data"
  mock_outputs = {
    kms_key_arn        = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000"
    history_table_name = "tb-mock"
    history_table_arn  = "arn:aws:dynamodb:us-east-2:111122223333:table/tb-mock"
    event_bus_name     = "evb-mock"
    event_bus_arn      = "arn:aws:events:us-east-2:111122223333:event-bus/evb-mock"
    history_queue_url  = "https://sqs.us-east-2.amazonaws.com/111122223333/sqs-mock"
    history_queue_arn  = "arn:aws:sqs:us-east-2:111122223333:sqs-mock"
    events_dlq_arn     = "arn:aws:sqs:us-east-2:111122223333:sqs-mock-dlq"
    alerts_topic_arn   = "arn:aws:sns:us-east-2:111122223333:sns-mock"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
  mock_outputs_merge_strategy_with_state  = "shallow"
}

dependency "edge" {
  config_path = "../edge"
  mock_outputs = {
    target_group_arn         = "arn:aws:elasticloadbalancing:us-east-2:111122223333:targetgroup/mock/0123456789abcdef"
    target_group_arn_suffix  = "targetgroup/mock/0123456789abcdef"
    load_balancer_arn_suffix = "app/mock/0123456789abcdef"
  }
  mock_outputs_allowed_terraform_commands = local.mock_commands
  mock_outputs_merge_strategy_with_state  = "shallow"
}

inputs = {
  permissions_boundary_name = local.env_vars.locals.permissions_boundary_name
  log_retention_days        = local.env_vars.locals.log_retention_days
  instance_type             = local.env_vars.locals.instance_type
  min_size                  = local.env_vars.locals.asg_min_size
  max_size                  = local.env_vars.locals.asg_max_size
  cpu_target_percent        = local.env_vars.locals.cpu_target_percent

  private_subnet_ids       = dependency.network.outputs.private_subnet_ids
  app_security_group_id    = dependency.network.outputs.app_security_group_id
  s3_endpoint_id           = dependency.network.outputs.s3_endpoint_id
  dynamodb_endpoint_id     = dependency.network.outputs.dynamodb_endpoint_id
  kms_key_arn              = dependency.data.outputs.kms_key_arn
  history_table_name       = dependency.data.outputs.history_table_name
  history_table_arn        = dependency.data.outputs.history_table_arn
  event_bus_name           = dependency.data.outputs.event_bus_name
  event_bus_arn            = dependency.data.outputs.event_bus_arn
  history_queue_url        = dependency.data.outputs.history_queue_url
  history_queue_arn        = dependency.data.outputs.history_queue_arn
  events_dlq_arn           = dependency.data.outputs.events_dlq_arn
  alerts_topic_arn         = dependency.data.outputs.alerts_topic_arn
  target_group_arn         = dependency.edge.outputs.target_group_arn
  target_group_arn_suffix  = dependency.edge.outputs.target_group_arn_suffix
  load_balancer_arn_suffix = dependency.edge.outputs.load_balancer_arn_suffix

  artifacts_bucket_name = local.bucket != "" ? local.bucket : local.offline ? "placeholder-artifacts" : tonumber(local.missing)
  bundle_key            = local.bundle_key != "" ? local.bundle_key : local.offline ? "over-engineered-simple-calculator-instance-version/dev/placeholder.tar.gz" : tonumber(local.missing)
  bundle_sha256         = local.bundle_sha256 != "" ? local.bundle_sha256 : local.offline ? sha256("placeholder") : tonumber(local.missing)
  allowed_origin        = local.origin != "" ? local.origin : local.offline ? "https://app.example.invalid" : tonumber(local.missing)
  cognito_user_pool_id  = local.user_pool_id != "" ? local.user_pool_id : local.offline ? "us-east-2_placeholder" : tonumber(local.missing)
  cognito_app_client_id = local.app_client_id != "" ? local.app_client_id : local.offline ? "placeholderplaceholder" : tonumber(local.missing)
}
