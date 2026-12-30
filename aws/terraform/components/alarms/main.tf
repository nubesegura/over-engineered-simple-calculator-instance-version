# The 16 alarms of the dev environment (central block) and the night mute rule. Names, descriptions and settings are
# those of the CloudFormation template; the two NAT gateway alarms are prod only and have no place on this path.
locals {
  alarms = {
    unhealthy-hosts = {
      descriptor          = "instance-unhealthy-hosts"
      description         = "At least one registered instance has failed the load balancer health check for 3 minutes. Look at the target group health reasons and the worker heartbeat on that instance."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 1
      evaluation_periods  = 3
      datapoints_to_alarm = 3
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "AWS/ApplicationELB", metric_name = "UnHealthyHostCount", statistic = "Maximum", period = 60, dimensions = { LoadBalancer = var.load_balancer_arn_suffix, TargetGroup = var.target_group_arn_suffix } }
    }
    healthy-below-min = {
      descriptor          = "instance-healthy-below-min"
      description         = "Fewer healthy instances than the minimum capacity for 3 minutes (no data counts as breaching). Check the Auto Scaling activity and the launch failure alerts."
      comparison_operator = "LessThanThreshold"
      threshold           = var.min_size
      evaluation_periods  = 3
      datapoints_to_alarm = 3
      treat_missing_data  = "breaching"
      metric              = { namespace = "AWS/ApplicationELB", metric_name = "HealthyHostCount", statistic = "Minimum", period = 60, dimensions = { LoadBalancer = var.load_balancer_arn_suffix, TargetGroup = var.target_group_arn_suffix } }
    }
    target-5xx = {
      descriptor          = "instance-target-5xx"
      description         = "The instances returned at least 5 server errors in 5 minutes. Read the API log group for the request ids. Muted at night in dev."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 5
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "AWS/ApplicationELB", metric_name = "HTTPCode_Target_5XX_Count", statistic = "Sum", period = 300, dimensions = { LoadBalancer = var.load_balancer_arn_suffix, TargetGroup = var.target_group_arn_suffix } }
    }
    elb-5xx = {
      descriptor          = "instance-elb-5xx"
      description         = "The load balancer itself returned at least 5 server errors in 5 minutes (no healthy target, rejected connections). Read the access logs for the error reason."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 5
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "AWS/ApplicationELB", metric_name = "HTTPCode_ELB_5XX_Count", statistic = "Sum", period = 300, dimensions = { LoadBalancer = var.load_balancer_arn_suffix } }
    }
    history-dlq = {
      descriptor          = "instance-history-dlq"
      description         = "A history message reached the dead-letter queue after 3 failed receives. Inspect it and redrive or discard."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 1
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "AWS/SQS", metric_name = "ApproximateNumberOfMessagesVisible", statistic = "Maximum", period = 60, dimensions = { QueueName = var.history_dlq_name } }
    }
    events-dlq = {
      descriptor          = "instance-events-dlq"
      description         = "An event could not be delivered to its target and reached the events dead-letter queue. Inspect it and replay from the archive if needed."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 1
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "AWS/SQS", metric_name = "ApproximateNumberOfMessagesVisible", statistic = "Maximum", period = 60, dimensions = { QueueName = var.events_dlq_name } }
    }
    queue-age = {
      descriptor          = "instance-queue-age"
      description         = "The oldest history message is at least 10 minutes old: the worker is not consuming. Check the worker log group and heartbeat."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 600
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "AWS/SQS", metric_name = "ApproximateAgeOfOldestMessage", statistic = "Maximum", period = 300, dimensions = { QueueName = var.history_queue_name } }
    }
    worker-failed = {
      descriptor          = "instance-worker-failed"
      description         = "The worker failed to process at least one message (outcome failed in the worker log). Muted at night in dev."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 1
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "OecalcInstance", metric_name = "WorkerMessageFailed", statistic = "Sum", period = 300 }
    }
    worker-heartbeat = {
      descriptor          = "instance-worker-heartbeat"
      description         = "No worker 'alive' line for 10 minutes on any instance (no data counts as breaching): the workers or the log path are down. Muted at night in dev."
      comparison_operator = "LessThanThreshold"
      threshold           = 1
      evaluation_periods  = 2
      datapoints_to_alarm = 2
      treat_missing_data  = "breaching"
      metric              = { namespace = "OecalcInstance", metric_name = "WorkerAlive", statistic = "Sum", period = 300 }
    }
    notifier-failed = {
      descriptor          = "instance-notifier-failed"
      description         = "An internal error could not be notified (ERROR_NOTIFIER_FAILED in the API log). Check the event bus and the outbound path. Muted at night in dev."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 1
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "OecalcInstance", metric_name = "ErrorNotifierFailed", statistic = "Sum", period = 300 }
    }
    table-throttle = {
      descriptor          = "instance-table-throttle"
      description         = "The history table throttled at least one request in 5 minutes (on-demand limits or a hot key)."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 1
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric_queries = [
        {
          id     = "reads"
          metric = { namespace = "AWS/DynamoDB", metric_name = "ReadThrottleEvents", statistic = "Sum", period = 300, dimensions = { TableName = var.history_table_name } }
        },
        {
          id     = "writes"
          metric = { namespace = "AWS/DynamoDB", metric_name = "WriteThrottleEvents", statistic = "Sum", period = 300, dimensions = { TableName = var.history_table_name } }
        },
        {
          id          = "throttled"
          label       = "Throttled table requests"
          expression  = "FILL(reads, 0) + FILL(writes, 0)"
          return_data = true
        },
      ]
    }
    at-max = {
      descriptor          = "instance-at-max"
      description         = "The group has run at its maximum size for 15 minutes: the cost guard is reached. Check the load and decide whether to raise the maximum."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = var.max_size
      evaluation_periods  = 3
      datapoints_to_alarm = 3
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "AWS/AutoScaling", metric_name = "GroupInServiceInstances", statistic = "Minimum", period = 300, dimensions = { AutoScalingGroupName = var.group_name } }
    }
    logs-silent = {
      descriptor          = "instance-logs-silent"
      description         = "The API log group received no events for 10 minutes (no data counts as breaching): the agent, the outbound path or the API is down. Muted at night in dev."
      comparison_operator = "LessThanThreshold"
      threshold           = 1
      evaluation_periods  = 2
      datapoints_to_alarm = 2
      treat_missing_data  = "breaching"
      metric              = { namespace = "AWS/Logs", metric_name = "IncomingLogEvents", statistic = "Sum", period = 300, dimensions = { LogGroupName = var.api_log_group_name } }
    }
    credits-low = {
      descriptor          = "instance-credits-low"
      description         = "The lowest CPU credit balance in the Auto Scaling group has been below 5 for 60 minutes. Standard credit mode holds the CPU at the baseline when no credits are left."
      comparison_operator = "LessThanThreshold"
      threshold           = 5
      evaluation_periods  = 12
      datapoints_to_alarm = 12
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "AWS/EC2", metric_name = "CPUCreditBalance", statistic = "Minimum", period = 300, dimensions = { AutoScalingGroupName = var.group_name } }
    }
    natswitch-errors = {
      descriptor          = "instance-natswitch-errors"
      description         = "The dev NAT switch function failed (also raised on purpose by the 08:15 check when it had to recover the gateway)."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 1
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "AWS/Lambda", metric_name = "Errors", statistic = "Sum", period = 300, dimensions = { FunctionName = var.switch_function_name } }
    }
    natswitch-dlq = {
      descriptor          = "instance-natswitch-dlq"
      description         = "A failed asynchronous invocation of the dev NAT switch function reached its dead-letter queue."
      comparison_operator = "GreaterThanOrEqualToThreshold"
      threshold           = 1
      evaluation_periods  = 1
      treat_missing_data  = "notBreaching"
      metric              = { namespace = "AWS/SQS", metric_name = "ApproximateNumberOfMessagesVisible", statistic = "Maximum", period = 60, dimensions = { QueueName = var.switch_dlq_name } }
    }
  }
}

module "alarms" {
  source = "git::https://github.com/nubesegura/nubesegura-terraform-modules.git//blocks/aws/cloudwatch-alarm?ref=v1.0.0"

  context     = var.context
  region_code = var.region_code
  env_type    = var.env_type

  alarms            = local.alarms
  alarm_action_arns = [var.alerts_topic_arn]
  ok_action_arns    = [var.alerts_topic_arn]
}

# While the dev NAT gateway is off (22:00 to 08:20), only the five alarms that depend on the outbound path stop
# notifying. The window follows the NAT schedules.
resource "aws_cloudwatch_alarm_mute_rule" "night" {
  name        = "almr-${var.region_code}-${var.context}-instance-night-${var.env_type}"
  description = "Mutes the alarms that need the outbound path while the dev NAT gateway is off (22:00 to 08:20 America/Panama)."

  rule {
    schedule {
      expression = "cron(0 22 * * *)"
      duration   = "PT10H20M"
      timezone   = "America/Panama"
    }
  }

  mute_targets {
    alarm_names = [for key in ["logs-silent", "worker-heartbeat", "worker-failed", "notifier-failed", "target-5xx"] : module.alarms.alarm_names[key]]
  }
}
