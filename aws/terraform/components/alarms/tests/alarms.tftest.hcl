# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {}

variables {
  context                  = "oecalc"
  region_code              = "useast2"
  env_type                 = "dev"
  alerts_topic_arn         = "arn:aws:sns:us-east-2:111122223333:sns-mock"
  load_balancer_arn_suffix = "app/mock/1"
  target_group_arn_suffix  = "targetgroup/mock/1"
  history_table_name       = "table"
  history_queue_name       = "history"
  history_dlq_name         = "history-dlq"
  events_dlq_name          = "events-dlq"
  group_name               = "group"
  api_log_group_name       = "api-log"
  switch_function_name     = "switch"
  switch_dlq_name          = "switch-dlq"
  min_size                 = 1
  max_size                 = 2
}

run "names_and_settings_of_the_template" {
  command = apply

  assert {
    condition = sort(values(output.alarm_names)) == tolist([
      "alrm-useast2-oecalc-instance-at-max-dev",
      "alrm-useast2-oecalc-instance-credits-low-dev",
      "alrm-useast2-oecalc-instance-elb-5xx-dev",
      "alrm-useast2-oecalc-instance-events-dlq-dev",
      "alrm-useast2-oecalc-instance-healthy-below-min-dev",
      "alrm-useast2-oecalc-instance-history-dlq-dev",
      "alrm-useast2-oecalc-instance-logs-silent-dev",
      "alrm-useast2-oecalc-instance-natswitch-dlq-dev",
      "alrm-useast2-oecalc-instance-natswitch-errors-dev",
      "alrm-useast2-oecalc-instance-notifier-failed-dev",
      "alrm-useast2-oecalc-instance-queue-age-dev",
      "alrm-useast2-oecalc-instance-table-throttle-dev",
      "alrm-useast2-oecalc-instance-target-5xx-dev",
      "alrm-useast2-oecalc-instance-unhealthy-hosts-dev",
      "alrm-useast2-oecalc-instance-worker-failed-dev",
      "alrm-useast2-oecalc-instance-worker-heartbeat-dev",
    ])
    error_message = "The 16 alarm names must equal the CloudFormation names."
  }

  # namespace metric statistic period evaluations datapoints operator threshold missing dimensions
  assert {
    condition = { for k, a in local.alarms : k => join(" ", [
      a.metric.namespace, a.metric.metric_name, a.metric.statistic, a.metric.period, a.evaluation_periods,
      try(a.datapoints_to_alarm, "-"), a.comparison_operator, a.threshold, a.treat_missing_data,
      join(",", [for n, d in try(a.metric.dimensions, {}) : "${n}=${d}"]),
      ]) if k != "table-throttle" } == {
      unhealthy-hosts   = "AWS/ApplicationELB UnHealthyHostCount Maximum 60 3 3 GreaterThanOrEqualToThreshold 1 notBreaching LoadBalancer=app/mock/1,TargetGroup=targetgroup/mock/1"
      healthy-below-min = "AWS/ApplicationELB HealthyHostCount Minimum 60 3 3 LessThanThreshold 1 breaching LoadBalancer=app/mock/1,TargetGroup=targetgroup/mock/1"
      target-5xx        = "AWS/ApplicationELB HTTPCode_Target_5XX_Count Sum 300 1 - GreaterThanOrEqualToThreshold 5 notBreaching LoadBalancer=app/mock/1,TargetGroup=targetgroup/mock/1"
      elb-5xx           = "AWS/ApplicationELB HTTPCode_ELB_5XX_Count Sum 300 1 - GreaterThanOrEqualToThreshold 5 notBreaching LoadBalancer=app/mock/1"
      history-dlq       = "AWS/SQS ApproximateNumberOfMessagesVisible Maximum 60 1 - GreaterThanOrEqualToThreshold 1 notBreaching QueueName=history-dlq"
      events-dlq        = "AWS/SQS ApproximateNumberOfMessagesVisible Maximum 60 1 - GreaterThanOrEqualToThreshold 1 notBreaching QueueName=events-dlq"
      queue-age         = "AWS/SQS ApproximateAgeOfOldestMessage Maximum 300 1 - GreaterThanOrEqualToThreshold 600 notBreaching QueueName=history"
      worker-failed     = "OecalcInstance WorkerMessageFailed Sum 300 1 - GreaterThanOrEqualToThreshold 1 notBreaching "
      worker-heartbeat  = "OecalcInstance WorkerAlive Sum 300 2 2 LessThanThreshold 1 breaching "
      notifier-failed   = "OecalcInstance ErrorNotifierFailed Sum 300 1 - GreaterThanOrEqualToThreshold 1 notBreaching "
      at-max            = "AWS/AutoScaling GroupInServiceInstances Minimum 300 3 3 GreaterThanOrEqualToThreshold 2 notBreaching AutoScalingGroupName=group"
      logs-silent       = "AWS/Logs IncomingLogEvents Sum 300 2 2 LessThanThreshold 1 breaching LogGroupName=api-log"
      credits-low       = "AWS/EC2 CPUCreditBalance Minimum 300 12 12 LessThanThreshold 5 notBreaching AutoScalingGroupName=group"
      natswitch-errors  = "AWS/Lambda Errors Sum 300 1 - GreaterThanOrEqualToThreshold 1 notBreaching FunctionName=switch"
      natswitch-dlq     = "AWS/SQS ApproximateNumberOfMessagesVisible Maximum 60 1 - GreaterThanOrEqualToThreshold 1 notBreaching QueueName=switch-dlq"
    }
    error_message = "Settings must equal the template (at-max uses Minimum, accepted difference 19)."
  }

  assert {
    condition = (
      [for q in local.alarms["table-throttle"].metric_queries : try(q.expression, "${q.metric.metric_name} ${q.metric.statistic} ${q.metric.period} ${q.metric.dimensions["TableName"]}")] ==
      ["ReadThrottleEvents Sum 300 table", "WriteThrottleEvents Sum 300 table", "FILL(reads, 0) + FILL(writes, 0)"] &&
      local.alarms["table-throttle"].threshold == 1 && local.alarms["table-throttle"].evaluation_periods == 1 &&
      local.alarms["table-throttle"].comparison_operator == "GreaterThanOrEqualToThreshold" &&
      local.alarms["table-throttle"].treat_missing_data == "notBreaching"
    )
    error_message = "The throttle alarm must equal the template."
  }

  assert {
    condition     = length(aws_cloudwatch_alarm_mute_rule.night.mute_targets[0].alarm_names) == 5
    error_message = "The night rule mutes five alarms."
  }
}
