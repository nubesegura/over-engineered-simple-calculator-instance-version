# Data key, history table, event bus with archive and rules, history and event queues and the alerts topic. Values
# equal aws/cloudformation/templates/nested/data.yaml. No backup: prod only, and this path is dev only.
data "aws_partition" "current" {}

data "aws_region" "current" {}

data "aws_caller_identity" "current" {}

locals {
  descriptor = "instance"
  dns_suffix = data.aws_partition.current.dns_suffix

  # Rules of the compute unit on the default bus: they publish to the topic and dead-letter to the events queue.
  # Built from the names, not read from that unit, which is applied later.
  rule_arn_prefix = "arn:${data.aws_partition.current.partition}:events:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:rule/evr-${var.region_code}-${var.context}-${local.descriptor}"
  launch_failed   = "${local.rule_arn_prefix}-launch-failed-${var.env_type}"
  deploy_failed   = "${local.rule_arn_prefix}-deploy-failed-${var.env_type}"
}

module "key" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/kms-key?ref=v1.0.0"

  context                             = var.context
  region_code                         = var.region_code
  env_type                            = var.env_type
  alias_descriptor                    = local.descriptor
  description                         = "Data key of the instance backend (${var.env_type})"
  policy_id                           = "key-policy-data"
  deletion_window_days                = var.kms_deletion_window_days
  via_services                        = ["dynamodb", "sqs", "sns", "backup"]
  restrict_to_caller_account          = true
  service_producers                   = ["events.${local.dns_suffix}", "cloudwatch.${local.dns_suffix}"]
  allow_events_without_source_account = true # EventBridge to encrypted topics takes no source condition
  name_tag                            = true
}

module "history_table" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/dynamodb-table?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "${local.descriptor}-history"
  hash_key    = "id"
  attributes = [
    { name = "id", type = "S" },
    { name = "record_type", type = "S" },
    { name = "occurred_at_id", type = "S" },
  ]
  global_secondary_indexes = [{ name = "by-occurred-at", hash_key = "record_type", range_key = "occurred_at_id" }]
  kms_key_arn              = module.key.key_arn
  point_in_time_recovery   = var.table_point_in_time_recovery
  deletion_protection      = var.table_deletion_protection
  contributor_insights     = var.table_contributor_insights
  throttle_alarms          = false # the template has none; the alarms unit holds the 16 of the design
}

module "bus" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/event-bus?ref=v1.0.0"

  context                = var.context
  region_code            = var.region_code
  env_type               = var.env_type
  descriptor             = local.descriptor
  archive_retention_days = var.event_archive_retention_days
  archive_description    = "Replay of calculation events after an incident."
}

module "rule_calc_performed" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/eventbridge-rule?ref=v1.0.0"

  context         = var.context
  region_code     = var.region_code
  env_type        = var.env_type
  name_descriptor = "${local.descriptor}-calc-performed"
  description     = "CalculationPerformed events to the history queue."
  bus_name        = module.bus.bus_name
  event_pattern = {
    source        = ["calculator.core"]
    "detail-type" = ["CalculationPerformed"]
  }
  target = {
    id          = "history-queue"
    arn         = module.history_queue.queue_arn
    max_age     = 86400
    max_retries = 185
    dlq_arn     = module.events_dlq.queue_arn
  }
}

module "rule_internal_errors" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/eventbridge-rule?ref=v1.0.0"

  context         = var.context
  region_code     = var.region_code
  env_type        = var.env_type
  name_descriptor = "${local.descriptor}-internal-errors"
  description     = "InternalErrorOccurred events to the alerts topic."
  bus_name        = module.bus.bus_name
  event_pattern = {
    source        = ["calculator.errors"]
    "detail-type" = ["InternalErrorOccurred"]
  }
  target = {
    id          = "alerts-topic"
    arn         = module.alerts.topic_arn
    max_age     = 86400
    max_retries = 185
    dlq_arn     = module.events_dlq.queue_arn
  }
}

module "history_queue" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/sqs-queue?ref=v1.0.0"

  context            = var.context
  region_code        = var.region_code
  env_type           = var.env_type
  descriptor         = "${local.descriptor}-history"
  kms_key_id         = module.key.key_arn
  visibility_timeout = 60
  retention_seconds  = 345600
  redrive            = { dlq_arn = module.history_dlq.queue_arn, max_receive_count = 3 }
  allow_rules        = [{ sid = "CalculationRuleSends", rule_arn = module.rule_calc_performed.rule_arn }]
}

module "history_dlq" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/sqs-queue?ref=v1.0.0"

  context           = var.context
  region_code       = var.region_code
  env_type          = var.env_type
  descriptor        = "${local.descriptor}-history-dlq"
  kms_key_id        = module.key.key_arn
  retention_seconds = 1209600
}

module "events_dlq" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/sqs-queue?ref=v1.0.0"

  context           = var.context
  region_code       = var.region_code
  env_type          = var.env_type
  descriptor        = "${local.descriptor}-events-dlq"
  kms_key_id        = module.key.key_arn
  retention_seconds = 1209600
  allow_rules = [
    { sid = "CalcPerformedRuleDeadLetter", rule_arn = module.rule_calc_performed.rule_arn },
    { sid = "InternalErrorsRuleDeadLetter", rule_arn = module.rule_internal_errors.rule_arn },
    { sid = "LaunchFailedRuleDeadLetter", rule_arn = local.launch_failed },
    { sid = "DeployFailedRuleDeadLetter", rule_arn = local.deploy_failed },
  ]
}

# The queue block has no redrive allow policy: who may use each queue as its dead-letter queue.
resource "aws_sqs_queue_redrive_allow_policy" "history" {
  queue_url            = module.history_queue.queue_url
  redrive_allow_policy = jsonencode({ redrivePermission = "denyAll" })
}

resource "aws_sqs_queue_redrive_allow_policy" "history_dlq" {
  queue_url = module.history_dlq.queue_url
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [module.history_queue.queue_arn]
  })
}

resource "aws_sqs_queue_redrive_allow_policy" "events_dlq" {
  queue_url            = module.events_dlq.queue_url
  redrive_allow_policy = jsonencode({ redrivePermission = "denyAll" })
}

module "alerts" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/sns-topic?ref=v1.0.0"

  context              = var.context
  region_code          = var.region_code
  env_type             = var.env_type
  descriptor           = "${local.descriptor}-alerts"
  kms_key_id           = module.key.key_arn
  publisher_rule_arns  = [module.rule_internal_errors.rule_arn, local.launch_failed, local.deploy_failed]
  allow_account_alarms = true
  email_endpoint       = var.alert_email
}
