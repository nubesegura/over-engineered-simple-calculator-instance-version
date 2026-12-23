# Offline: the AWS provider is mocked, nothing is created.
mock_provider "aws" {
  mock_data "aws_region" {
    defaults = { region = "us-east-2" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:us-east-2:111122223333:key/00000000-0000-0000-0000-000000000000" }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:us-east-2:111122223333:sns-useast2-oecalc-instance-alerts-dev" }
  }
}

variables {
  context                      = "oecalc"
  region_code                  = "useast2"
  env_type                     = "dev"
  kms_deletion_window_days     = 7
  event_archive_retention_days = 14
  table_point_in_time_recovery = false
  table_deletion_protection    = false
  table_contributor_insights   = false
  # The topic block refuses reserved example domains; built in two parts so that no address is written in the file.
  alert_email = join("@", ["alerts", "calc-fixture.dev"])
}

run "names_and_dead_letter_rules" {
  command = apply

  assert {
    condition = [
      output.history_table_name, output.event_bus_name, output.history_queue_name,
      output.history_dlq_name, output.events_dlq_name,
      ] == [
      "tb-useast2-oecalc-instance-history-dev", "evb-useast2-oecalc-instance-dev", "sqs-useast2-oecalc-instance-history-dev",
      "sqs-useast2-oecalc-instance-history-dlq-dev", "sqs-useast2-oecalc-instance-events-dlq-dev",
    ]
    error_message = "Names must equal the CloudFormation names."
  }

  assert {
    condition = (
      jsondecode(aws_sqs_queue_redrive_allow_policy.history_dlq.redrive_allow_policy).sourceQueueArns ==
      ["arn:aws:sqs:us-east-2:111122223333:sqs-useast2-oecalc-instance-history-dev"]
    )
    error_message = "Only the history queue may use the history dead-letter queue."
  }
}

run "an_empty_address_is_refused" {
  command = plan

  variables {
    alert_email = ""
  }

  expect_failures = [var.alert_email]
}
