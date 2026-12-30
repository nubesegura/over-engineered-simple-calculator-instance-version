# Servers of the instance backend: instance role and profile, log groups with their metric filters, the Session Manager
# preferences, the launch template and Auto Scaling group with both hooks and policies (central block) and the two
# default-bus rules. An apply replaces no server: the pipeline starts the instance refresh (ADR 0010).
data "aws_partition" "current" {}

data "aws_region" "current" {}

data "aws_caller_identity" "current" {}

data "aws_default_tags" "current" {}

# A new public Amazon Linux 2023 arm64 image arrives only with a deployment. The block refuses an SSM alias.
data "aws_ssm_parameter" "ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

locals {
  stem       = "${var.region_code}-${var.context}-instance"
  partition  = data.aws_partition.current.partition
  dns_suffix = data.aws_partition.current.dns_suffix
  region     = data.aws_region.current.region
  arn_suffix = "${local.region}:${data.aws_caller_identity.current.account_id}"
  tags       = data.aws_default_tags.current.tags

  log_groups = toset(["api", "worker", "system", "session"])
  # ARNs of the groups the agent writes to; the session transcripts have their own statement.
  agent_log_arns = [for k in ["api", "worker", "system"] : "${aws_cloudwatch_log_group.this[k].arn}:*"]

  # Metric of each JSON log line that an alarm watches.
  metric_filters = {
    WorkerMessageFailed = { group = "worker", pattern = "{ $.outcome = \"failed\" }" }
    WorkerAlive         = { group = "worker", pattern = "{ $.message = \"alive\" }" }
    ErrorNotifierFailed = { group = "api", pattern = "{ $.message = \"ERROR_NOTIFIER_FAILED\" }" }
  }

  # Only plain configuration and resource names: no secret.
  user_data = templatefile("${path.module}/user-data.sh.tftpl", {
    artifacts_bucket_name   = var.artifacts_bucket_name
    bundle_key              = var.bundle_key
    bundle_sha256           = var.bundle_sha256
    env_type                = var.env_type
    allowed_origin          = var.allowed_origin
    cognito_user_pool_id    = var.cognito_user_pool_id
    cognito_app_client_id   = var.cognito_app_client_id
    aws_region              = local.region
    history_table_name      = var.history_table_name
    history_index_name      = "by-occurred-at"
    event_bus_name          = var.event_bus_name
    history_queue_url       = var.history_queue_url
    auto_scaling_group_name = module.group.group_name
    drain_hook_name         = module.group.termination_hook_name
    launch_hook_name        = module.group.launch_hook_name
  })
}

resource "aws_cloudwatch_log_group" "this" {
  for_each = local.log_groups

  name              = "lg-${local.stem}-${each.key}-${var.env_type}"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_metric_filter" "this" {
  for_each = local.metric_filters

  name           = each.key
  log_group_name = aws_cloudwatch_log_group.this[each.value.group].name
  pattern        = each.value.pattern

  metric_transformation {
    namespace = "OecalcInstance"
    name      = each.key
    value     = "1"
    unit      = "Count"
  }
}

resource "aws_ssm_document" "session" {
  name            = "ssmd-${local.stem}-session-${var.env_type}"
  document_type   = "Session"
  document_format = "JSON"

  content = jsonencode({
    schemaVersion = "1.0"
    description   = "Session Manager preferences of the instance backend (transcripts to the session log group)."
    sessionType   = "Standard_Stream"
    inputs = {
      cloudWatchLogGroupName      = aws_cloudwatch_log_group.this["session"].name
      cloudWatchEncryptionEnabled = false # dev log groups use the service managed key
      cloudWatchStreamingEnabled  = true
      s3BucketName                = ""
      s3KeyPrefix                 = ""
      s3EncryptionEnabled         = true
      kmsKeyId                    = ""
      idleSessionTimeout          = "20"
      maxSessionDuration          = ""
      runAsEnabled                = false
      runAsDefaultUser            = ""
      shellProfile                = { linux = "", windows = "" }
    }
  })
}

resource "aws_iam_role" "instance" {
  name                 = "iamr-${local.stem}-ec2-${var.env_type}"
  description          = "Runtime role of the instances; least privilege, no iam, sts, secrets or parameter reads."
  permissions_boundary = "arn:${local.partition}:iam::${data.aws_caller_identity.current.account_id}:policy/${var.permissions_boundary_name}"
  max_session_duration = 3600

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.${local.dns_suffix}" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "runtime" {
  name = "iamp-${local.stem}-runtime-${var.env_type}"
  role = aws_iam_role.instance.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "PublishCalculationEvents"
        Effect   = "Allow"
        Action   = "events:PutEvents"
        Resource = var.event_bus_arn
      },
      {
        Sid      = "ConsumeHistoryQueue"
        Effect   = "Allow"
        Action   = ["sqs:ReceiveMessage", "sqs:DeleteMessage"]
        Resource = var.history_queue_arn
      },
      {
        Sid       = "HistoryTableThroughTheGatewayEndpoint"
        Effect    = "Allow"
        Action    = ["dynamodb:PutItem", "dynamodb:Query"]
        Resource  = [var.history_table_arn, "${var.history_table_arn}/index/*"]
        Condition = { StringEquals = { "aws:SourceVpce" = var.dynamodb_endpoint_id } }
      },
      {
        Sid       = "DataKeyThroughQueueAndTableOnly"
        Effect    = "Allow"
        Action    = ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
        Resource  = var.kms_key_arn
        Condition = { StringEquals = { "kms:ViaService" = ["sqs.${local.region}.${local.dns_suffix}", "dynamodb.${local.region}.${local.dns_suffix}"] } }
      },
      {
        Sid       = "BundleOfThisEnvironmentThroughTheGatewayEndpoint"
        Effect    = "Allow"
        Action    = "s3:GetObject"
        Resource  = "arn:${local.partition}:s3:::${var.artifacts_bucket_name}/${local.tags["repo-name"]}/${var.env_type}/*"
        Condition = { StringEquals = { "aws:SourceVpce" = var.s3_endpoint_id } }
      },
      {
        Sid      = "CompleteTheHooksOfThisGroup"
        Effect   = "Allow"
        Action   = "autoscaling:CompleteLifecycleAction"
        Resource = "arn:${local.partition}:autoscaling:${local.arn_suffix}:autoScalingGroup:*:autoScalingGroupName/${module.group.group_name}"
      },
      {
        Sid      = "ShipLogsToTheThreeGroups"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
        Resource = local.agent_log_arns
      },
      {
        Sid    = "ListLogGroupsForTheAgent"
        Effect = "Allow"
        Action = "logs:DescribeLogGroups"
        # List action without resource-level permissions.
        Resource = "*"
      },
    ]
  })
}

resource "aws_iam_role_policy" "session" {
  name = "iamp-${local.stem}-session-${var.env_type}"
  role = aws_iam_role.instance.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "SessionManagerChannels"
        Effect = "Allow"
        Action = [
          "ssm:UpdateInstanceInformation",
          "ssmmessages:CreateControlChannel",
          "ssmmessages:CreateDataChannel",
          "ssmmessages:OpenControlChannel",
          "ssmmessages:OpenDataChannel",
        ]
        # These actions do not support resource-level permissions.
        Resource = "*"
      },
      {
        Sid      = "SessionTranscripts"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
        Resource = "${aws_cloudwatch_log_group.this["session"].arn}:*"
      },
    ]
  })
}

resource "aws_iam_instance_profile" "instance" {
  name = "iamip-${local.stem}-ec2-${var.env_type}"
  role = aws_iam_role.instance.name

  # The servers need these permissions from their first start (they complete the launch hook).
  depends_on = [aws_iam_role_policy.runtime, aws_iam_role_policy.session]
}

module "group" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/ec2-autoscaling?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type
  descriptor  = "instance"

  image_id             = nonsensitive(data.aws_ssm_parameter.ami.value)
  instance_type        = var.instance_type
  instance_profile_arn = aws_iam_instance_profile.instance.arn
  security_group_ids   = [var.app_security_group_id]
  subnet_ids           = var.private_subnet_ids
  user_data_base64     = base64encode(local.user_data)

  min_size          = var.min_size
  max_size          = var.max_size
  target_group_arns = [var.target_group_arn]

  health_check_grace_period = 60
  default_instance_warmup   = 120
  launch_hook               = { heartbeat_seconds = 600, default_result = "CONTINUE" }
  termination_hook          = { descriptor = "drain", heartbeat_seconds = 90, default_result = "CONTINUE" }

  target_tracking = {
    requests = {
      target_value           = 1000
      predefined_metric_type = "ALBRequestCountPerTarget"
      resource_label         = "${var.load_balancer_arn_suffix}/${var.target_group_arn_suffix}"
    }
    cpu = {
      target_value           = var.cpu_target_percent
      predefined_metric_type = "ASGAverageCPUUtilization"
    }
  }

  propagated_tags = local.tags
}

module "rule_launch_failed" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/eventbridge-rule?ref=v1.0.0"

  context         = var.context
  region_code     = var.region_code
  env_type        = var.env_type
  name_descriptor = "instance-launch-failed"
  description     = "Unsuccessful launch or termination of an instance of this Auto Scaling group."
  bus_name        = "default"
  event_pattern_json = jsonencode({
    "source" : ["aws.autoscaling"],
    "detail-type" : ["EC2 Instance Launch Unsuccessful", "EC2 Instance Terminate Unsuccessful"],
    "detail" : { "AutoScalingGroupName" : [module.group.group_name] },
  })
  target = local.alert_target
}

module "rule_deploy_failed" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/eventbridge-rule?ref=v1.0.0"

  context         = var.context
  region_code     = var.region_code
  env_type        = var.env_type
  name_descriptor = "instance-deploy-failed"
  description     = "Failed or rolled back instance refresh of this Auto Scaling group."
  bus_name        = "default"
  event_pattern_json = jsonencode({
    "source" : ["aws.autoscaling"],
    "detail-type" : [
      "EC2 Auto Scaling Instance Refresh Failed",
      "EC2 Auto Scaling Instance Refresh Rollback Started",
      "EC2 Auto Scaling Instance Refresh Rollback Failed",
    ],
    "detail" : { "AutoScalingGroupName" : [module.group.group_name] },
  })
  target = local.alert_target
}

# The topic and dead-letter queue policies of the data unit already name both rules.
locals {
  alert_target = {
    id          = "alerts-topic"
    arn         = var.alerts_topic_arn
    max_age     = 86400
    max_retries = 185
    dlq_arn     = var.events_dlq_arn
  }
}
