# NAT switch: the function (outside the VPC) with its role, log group and dead-letter queue, the two schedules and the
# 08:15 check. The function creates the NAT gateway and the private default route at run time; neither is in the state.
# The package is built and uploaded before the plan; only its location and hash come in.
data "aws_partition" "current" {}

data "aws_region" "current" {}

data "aws_caller_identity" "current" {}

data "aws_default_tags" "current" {}

locals {
  stem       = "${var.region_code}-${var.context}-instance"
  arn_suffix = "${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}"
  ec2_arn    = "arn:${data.aws_partition.current.partition}:ec2:${local.arn_suffix}"
  tags       = data.aws_default_tags.current.tags

  # Stack names of the CloudFormation path: the handler reads their status. They do not exist on this path, so its
  # guards never act.
  stack_names = { for s in ["foundation", "app"] : s => "stk-${local.stem}-${s}-${var.env_type}" }
}

module "dead_letter_queue" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/sqs-queue?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "instance-natswitch-dlq"

  kms_key_id        = var.kms_key_arn
  retention_seconds = 1209600
}

resource "aws_sqs_queue_redrive_allow_policy" "dead_letter" {
  queue_url            = module.dead_letter_queue.queue_url
  redrive_allow_policy = jsonencode({ redrivePermission = "denyAll" })
}

module "schedules" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/nat-scheduler?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "instance"

  function_arn              = module.function.function_arn
  off_schedule              = var.off_schedule
  on_schedule               = var.on_schedule
  time_zone                 = var.time_zone
  enabled                   = var.schedule_enabled
  dead_letter_queue_arn     = module.dead_letter_queue.queue_arn
  kms_key_arn               = var.kms_key_arn
  permissions_boundary_name = var.permissions_boundary_name
  public_subnet_id          = var.public_subnet_id
  eip_allocation_id         = var.eip_allocation_id
  private_route_table_id    = var.private_route_table_id
  nat_gateway_tags          = local.tags
}

module "function" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/lambda-function?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  service     = "instance-natswitch"

  runtime      = "python3.14"
  architecture = "arm64"
  handler      = "handler.handler"
  memory_mb    = 256
  timeout_s    = 840
  artifact     = var.artifact
  create_alias = false
  tracing      = false # X-Ray is prod only and this path is dev only.

  log_retention_days        = var.log_retention_days
  permissions_boundary_name = var.permissions_boundary_name
  trust_source_account      = true
  dead_letter               = { queue_arn = module.dead_letter_queue.queue_arn, kms_key_arn = var.kms_key_arn }
  alarm_topic_arn           = var.alert_topic_arn
  alarms                    = {} # The alarms unit owns the alarms of this function.

  # The block statements plus the two that this handler and the template need.
  statements = concat(module.schedules.function_statements, [
    {
      sid       = "UseOwnVpcForNatGateway"
      actions   = ["ec2:CreateNatGateway"]
      resources = ["${local.ec2_arn}:vpc/${var.vpc_id}"]
      condition = {}
    },
    {
      sid       = "ReadTheStackStatusOfThisProject"
      actions   = ["cloudformation:DescribeStacks"]
      resources = [for name in values(local.stack_names) : "arn:${data.aws_partition.current.partition}:cloudformation:${local.arn_suffix}:stack/${name}/*"]
      condition = {}
    },
  ])

  environment = {
    PUBLIC_SUBNET_ID       = var.public_subnet_id
    EIP_ALLOCATION_ID      = var.eip_allocation_id
    PRIVATE_ROUTE_TABLE_ID = var.private_route_table_id
    NETWORK_STACK_NAME     = local.stack_names["foundation"]
    APP_STACK_NAME         = local.stack_names["app"]
    NAT_GATEWAY_NAME       = module.schedules.nat_gateway_name
    TAG_TEAM_OWNER         = local.tags["team-owner"]
    TAG_PROJECT_NAME       = local.tags["project-name"]
    TAG_APP_NAME           = local.tags["app-name"]
    TAG_REPO_NAME          = local.tags["repo-name"]
    TAG_ENV_TYPE           = local.tags["env-type"]
  }
}

# Scheduler already retries twice; one more Lambda attempt, and no run later than one hour after its schedule.
resource "aws_lambda_function_event_invoke_config" "function" {
  function_name                = module.function.function_name
  maximum_retry_attempts       = 1
  maximum_event_age_in_seconds = 3600
}

# Recovers a missed or failed morning run: the function fails after restoring the path, so the errors alarm mails.
resource "aws_scheduler_schedule" "check" {
  name                         = "evs-${local.stem}-nat-check-${var.env_type}"
  description                  = "Check the NAT gateway after the morning start and restore it"
  state                        = var.schedule_enabled ? "ENABLED" : "DISABLED"
  schedule_expression          = var.check_schedule
  schedule_expression_timezone = var.time_zone

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = module.function.function_arn
    role_arn = module.schedules.schedule_role_arn
    input    = jsonencode({ action = "check" })

    retry_policy {
      maximum_retry_attempts       = 2
      maximum_event_age_in_seconds = 3600
    }

    dead_letter_config {
      arn = module.dead_letter_queue.queue_arn
    }
  }

  # The service checks the role, with its policy, when the schedule is created.
  depends_on = [module.schedules]
}
