# IaC resource mapping - Terraform and CloudFormation

The AWS infrastructure of this repository is written twice: CloudFormation, with the SAM transform for the NAT switch function
(`aws/cloudformation/`), and Terraform with Terragrunt on the central modules (`aws/terraform/`). This page maps one to the other,
so a change in one tool can be carried to the other.

`dev` is deployed with CloudFormation, or with Terraform when the variable `IAC_TOOL` is `terraform`; one environment uses one tool
at a time. `prod` is deployed with CloudFormation only, and the Terraform tree holds `dev` only
([technical.md](technical.md#terraform-path-dev)).

## Units and stacks

Terragrunt units are under `aws/terraform/environments/dev/`, components under `aws/terraform/components/` and templates under
`aws/cloudformation/templates/`.

| Terragrunt unit | Terraform component | CloudFormation stack or nested template (logical id) |
|---|---|---|
| `network` | `network` | `nested/network.yaml` (`NetworkStack`), network part; `nested/app.yaml` (`AppStack`), security groups |
| `data` | `data` | `nested/data.yaml` (`DataStack`); e-mail subscription in `root-foundation.yaml` |
| `nat-scheduler` | `nat-scheduler` | `nested/network.yaml` (`NetworkStack`), NAT switch part |
| `edge` | `edge` | `nested/app.yaml` (`AppStack`), load balancer part |
| `compute` | `compute` | `nested/app.yaml` (`AppStack`), server part |
| `alarms` | `alarms` | `nested/app.yaml` (`AppStack`), alarm part |
| `root.hcl` and the `dependency` blocks | - | `root-foundation.yaml` and `root-app.yaml` (`AWS::CloudFormation::Stack`) |

CloudFormation has two root stacks: foundation (`DataStack`, `NetworkStack`) and app (`AppStack`).

## Blocks

Blocks come from `nubesegura-terraform-modules`. The commit of each tag is recorded in `aws/terraform/block-pins.txt`.

| Block | Pinned tag | Module names here | CloudFormation resources it replaces |
|---|---|---|---|
| `vpc` | v0.4.0 | `module.vpc` | VPC, subnets, internet gateway, route tables, public route, S3 endpoint, NAT Elastic IP |
| `security-group` | v0.4.0 | `module.sg_alb`, `module.sg_app` | `AWS::EC2::SecurityGroup` and its rules |
| `lambda-function` | v0.4.0 | `module.function` | `AWS::Serverless::Function`, its role and log group |
| `nat-scheduler` | v0.4.0 | `module.schedules` | Scheduler role, on and off `AWS::Scheduler::Schedule` |
| `alb` | v0.4.0 | `module.alb` | Load balancer, target group, HTTPS listener, web ACL association |
| `sqs-queue` | v0.4.0 | `module.dead_letter_queue` | Switch dead-letter queue and its policy |
| `sqs-queue` | v0.5.0 | `module.history_queue`, `module.history_dlq`, `module.events_dlq` | `AWS::SQS::Queue`, `AWS::SQS::QueuePolicy` |
| `kms-key` | v0.5.0 | `module.key` | `AWS::KMS::Key`, `AWS::KMS::Alias` |
| `dynamodb-table` | v0.5.0 | `module.history_table` | `AWS::DynamoDB::Table` |
| `event-bus` | v0.5.0 | `module.bus` | Event bus, bus policy, archive |
| `eventbridge-rule` | v0.5.0 | `module.rule_calc_performed`, `module.rule_internal_errors` | `AWS::Events::Rule` on the application bus |
| `eventbridge-rule` | v0.4.0 | `module.rule_launch_failed`, `module.rule_deploy_failed` | `AWS::Events::Rule` on the default bus |
| `sns-topic` | v0.5.0 | `module.alerts` | Topic, topic policy, e-mail subscription |
| `ec2-autoscaling` | v0.6.0 | `module.group` | Launch template, Auto Scaling group, drain hook, scaling policies |
| `cloudwatch-alarm` | v0.5.0 | `module.alarms` | `AWS::CloudWatch::Alarm` |

## Resource types

Terraform addresses inside a block are written `module.<name>` -> `aws_x.y`. **Kind** column:

- **1:1** - one resource in each tool.
- **Property** - a separate resource in Terraform, a property of another resource in CloudFormation.
- **SAM** - CloudFormation creates it from a SAM resource (`AWS::Serverless::*`).
- **Reference** - not a managed resource in either tool: a lookup.
- **Terraform only** / **CloudFormation only** - no counterpart; see "Only in one tool".

### network

| Terraform | Block | CloudFormation | Kind |
|---|---|---|---|
| `module.vpc` -> `aws_vpc.this` | `vpc` | `Vpc` (`AWS::EC2::VPC`) | 1:1 |
| `module.vpc` -> `aws_default_security_group.this` | `vpc` | - | Terraform only |
| `module.vpc` -> `aws_subnet.public` | `vpc` | `PublicSubnetA`, `PublicSubnetB` (`AWS::EC2::Subnet`) | 1:1 |
| `module.vpc` -> `aws_subnet.private` | `vpc` | `PrivateSubnetA`, `PrivateSubnetB` (`AWS::EC2::Subnet`) | 1:1 |
| `module.vpc` -> `aws_internet_gateway.this` | `vpc` | `InternetGateway` (`AWS::EC2::InternetGateway`) | 1:1 |
| `vpc_id` of `aws_internet_gateway.this` | `vpc` | `InternetGatewayAttachment` (`AWS::EC2::VPCGatewayAttachment`) | CloudFormation only |
| `module.vpc` -> `aws_route_table.public`, `aws_route_table.private` | `vpc` | `PublicRouteTable`, `PrivateRouteTable` (`AWS::EC2::RouteTable`) | 1:1 |
| `module.vpc` -> `aws_route.public_default` | `vpc` | `PublicDefaultRoute` (`AWS::EC2::Route`) | 1:1 |
| `module.vpc` -> `aws_route_table_association.public` | `vpc` | `PublicSubnetARouteTableAssociation`, `PublicSubnetBRouteTableAssociation` | 1:1 |
| `module.vpc` -> `aws_route_table_association.private` | `vpc` | `PrivateSubnetARouteTableAssociation`, `PrivateSubnetBRouteTableAssociation` | 1:1 |
| `module.vpc` -> `aws_vpc_endpoint.s3` | `vpc` | `S3Endpoint` (`AWS::EC2::VPCEndpoint`) | 1:1 |
| `aws_vpc_endpoint_policy.s3` | component | `PolicyDocument` of `S3Endpoint` | Property |
| `aws_vpc_endpoint.dynamodb` | component | `DynamoDbEndpoint` (`AWS::EC2::VPCEndpoint`) | 1:1 |
| `module.vpc` -> `aws_eip.nat` | `vpc` | `NatEip` (`AWS::EC2::EIP`) | 1:1 |
| `module.sg_alb` -> `aws_security_group.this` | `security-group` | `AlbSecurityGroup` (`AWS::EC2::SecurityGroup`) | 1:1 |
| `module.sg_app` -> `aws_security_group.this` | `security-group` | `InstanceSecurityGroup` (`AWS::EC2::SecurityGroup`) | 1:1 |
| `module.sg_alb` -> `aws_vpc_security_group_ingress_rule.this` | `security-group` | `SecurityGroupIngress` of `AlbSecurityGroup` | Property |
| `module.sg_app` -> `aws_vpc_security_group_ingress_rule.this` | `security-group` | `InstanceFromAlbIngress` (`AWS::EC2::SecurityGroupIngress`) | 1:1 |
| both modules -> `aws_vpc_security_group_egress_rule.this` | `security-group` | `SecurityGroupEgress` of both groups | Property |

### data

| Terraform | Block | CloudFormation | Kind |
|---|---|---|---|
| `module.key` -> `aws_kms_key.this` | `kms-key` | `KeyDev` in `dev`, `KeyProd` in `prod` (`AWS::KMS::Key`) | 1:1 |
| `module.key` -> `aws_kms_alias.this` | `kms-key` | `KeyAlias` (`AWS::KMS::Alias`) | 1:1 |
| `module.history_table` -> `aws_dynamodb_table.this` | `dynamodb-table` | `HistoryTable` (`AWS::DynamoDB::Table`) | 1:1 |
| `aws_dynamodb_contributor_insights.table`, `.index` (off in `dev`) | `dynamodb-table` | `ContributorInsightsSpecification` of `HistoryTable` (`prod`) | Property |
| `module.bus` -> `aws_cloudwatch_event_bus.this` | `event-bus` | `EventBus` (`AWS::Events::EventBus`) | 1:1 |
| `module.bus` -> `aws_cloudwatch_event_bus_policy.this` | `event-bus` | `EventBusPolicy` (`AWS::Events::EventBusPolicy`) | 1:1 |
| `module.bus` -> `aws_cloudwatch_event_archive.this` | `event-bus` | `EventArchive` (`AWS::Events::Archive`) | 1:1 |
| rule modules -> `aws_cloudwatch_event_rule.this` | `eventbridge-rule` | `CalculationPerformedRule`, `InternalErrorsRule` (`AWS::Events::Rule`) | 1:1 |
| rule modules -> `aws_cloudwatch_event_target.this` | `eventbridge-rule` | `Targets` of those rules | Property |
| queue modules -> `aws_sqs_queue.this` | `sqs-queue` | `HistoryQueue`, `HistoryDlq`, `EventsDlq` (`AWS::SQS::Queue`) | 1:1 |
| queue modules -> `aws_sqs_queue_policy.this` | `sqs-queue` | `HistoryQueuePolicy`, `HistoryDlqPolicy`, `EventsDlqPolicy` (`AWS::SQS::QueuePolicy`) | 1:1 |
| `aws_sqs_queue_redrive_allow_policy.history`, `.history_dlq`, `.events_dlq` | component | `RedriveAllowPolicy` of each queue | Property |
| `module.alerts` -> `aws_sns_topic.this` | `sns-topic` | `AlertsTopic` (`AWS::SNS::Topic`) | 1:1 |
| `module.alerts` -> `aws_sns_topic_policy.this` | `sns-topic` | `AlertsTopicPolicy` (`AWS::SNS::TopicPolicy`) | 1:1 |
| `module.alerts` -> `aws_sns_topic_subscription.email` | `sns-topic` | `AlertsEmailSubscription` (`AWS::SNS::Subscription`, foundation root) | 1:1 |

### nat-scheduler

| Terraform | Block | CloudFormation | Kind |
|---|---|---|---|
| `module.function` -> `aws_lambda_function.this` | `lambda-function` | `SwitchFunction` (`AWS::Serverless::Function`) | SAM |
| `aws_lambda_function_event_invoke_config.function` | component | `EventInvokeConfig` of `SwitchFunction` | Property |
| `module.function` -> `aws_iam_role.this` | `lambda-function` | `SwitchRole` (`AWS::IAM::Role`) | 1:1 |
| `module.function` -> `aws_iam_role_policy.this` | `lambda-function` | `Policies` of `SwitchRole` | Property |
| `module.function` -> `aws_cloudwatch_log_group.this` | `lambda-function` | `SwitchLogGroup` (`AWS::Logs::LogGroup`) | 1:1 |
| `module.dead_letter_queue` -> `aws_sqs_queue.this` | `sqs-queue` | `SwitchDlq` (`AWS::SQS::Queue`) | 1:1 |
| `module.dead_letter_queue` -> `aws_sqs_queue_policy.this` | `sqs-queue` | `SwitchDlqPolicy` (`AWS::SQS::QueuePolicy`) | 1:1 |
| `aws_sqs_queue_redrive_allow_policy.dead_letter` | component | `RedriveAllowPolicy` of `SwitchDlq` | Property |
| `module.schedules` -> `aws_iam_role.schedules` | `nat-scheduler` | `SchedulerRole` (`AWS::IAM::Role`) | 1:1 |
| `module.schedules` -> `aws_iam_role_policy.schedules` | `nat-scheduler` | `Policies` of `SchedulerRole` | Property |
| `module.schedules` -> `aws_scheduler_schedule.this` (`on`, `off`) | `nat-scheduler` | `NatOnSchedule`, `NatOffSchedule` (`AWS::Scheduler::Schedule`) | 1:1 |
| `aws_scheduler_schedule.check` | component | `NatCheckSchedule` (`AWS::Scheduler::Schedule`) | 1:1 |

### edge

| Terraform | Block | CloudFormation | Kind |
|---|---|---|---|
| `module.alb` -> `aws_lb.this` | `alb` | `LoadBalancer` (`AWS::ElasticLoadBalancingV2::LoadBalancer`) | 1:1 |
| `module.alb` -> `aws_lb_target_group.this` | `alb` | `TargetGroup` (`AWS::ElasticLoadBalancingV2::TargetGroup`) | 1:1 |
| `module.alb` -> `aws_lb_listener.https` | `alb` | `HttpsListener` (`AWS::ElasticLoadBalancingV2::Listener`) | 1:1 |
| `module.alb` -> `aws_wafv2_web_acl_association.this` (with a web ACL) | `alb` | `WebAclAssociation` (`AWS::WAFv2::WebACLAssociation`) | 1:1 |
| `aws_ssm_parameter.dns_name` | component | `ApiDnsNameParameter` (`AWS::SSM::Parameter`) | 1:1 |
| `aws_ssm_parameter.hosted_zone_id` | component | `ApiHostedZoneIdParameter` (`AWS::SSM::Parameter`) | 1:1 |
| `data.aws_ssm_parameter.certificate` | component | Parameter `CertificateArn` (SSM parameter type) | Reference |
| `data.aws_ssm_parameter.access_logs_bucket` | component | Parameter `AlbLogsBucketName` (SSM parameter type) | Reference |

The block also declares `aws_lb_listener.http` and `aws_lb_listener_rule.this`; this repository creates neither.

### compute

| Terraform | Block | CloudFormation | Kind |
|---|---|---|---|
| `aws_iam_role.instance` | component | `InstanceRole` (`AWS::IAM::Role`) | 1:1 |
| `aws_iam_role_policy.runtime`, `aws_iam_role_policy.session` | component | `Policies` of `InstanceRole` | Property |
| `aws_iam_instance_profile.instance` | component | `InstanceProfile` (`AWS::IAM::InstanceProfile`) | 1:1 |
| `aws_cloudwatch_log_group.this` | component | `ApiLogGroup`, `WorkerLogGroup`, `SessionLogGroup`, `SystemLogGroup` (`AWS::Logs::LogGroup`) | 1:1 |
| `aws_cloudwatch_log_metric_filter.this` | component | `WorkerFailedMetricFilter`, `WorkerAliveMetricFilter`, `NotifierFailedMetricFilter` (`AWS::Logs::MetricFilter`) | 1:1 |
| `aws_ssm_document.session` | component | `SessionDocument` (`AWS::SSM::Document`) | 1:1 |
| `module.group` -> `aws_launch_template.this` | `ec2-autoscaling` | `LaunchTemplate` (`AWS::EC2::LaunchTemplate`) | 1:1 |
| `module.group` -> `aws_autoscaling_group.this` | `ec2-autoscaling` | `AutoScalingGroup` (`AWS::AutoScaling::AutoScalingGroup`) | 1:1 |
| `module.group` -> `aws_autoscaling_lifecycle_hook.launch` | `ec2-autoscaling` | - | Terraform only |
| `module.group` -> `aws_autoscaling_lifecycle_hook.termination` | `ec2-autoscaling` | `DrainLifecycleHook` (`AWS::AutoScaling::LifecycleHook`) | 1:1 |
| `module.group` -> `aws_autoscaling_policy.target_tracking` | `ec2-autoscaling` | `RequestsPerTargetPolicy`, `CpuTargetPolicy` (`AWS::AutoScaling::ScalingPolicy`) | 1:1 |
| `module.rule_launch_failed`, `module.rule_deploy_failed` -> `aws_cloudwatch_event_rule.this` | `eventbridge-rule` | `LaunchFailedRule`, `DeployFailedRule` (`AWS::Events::Rule`) | 1:1 |
| same modules -> `aws_cloudwatch_event_target.this` | `eventbridge-rule` | `Targets` of those rules | Property |
| `data.aws_ssm_parameter.ami` | component | Parameter `AmiId` (SSM parameter type) | Reference |

### alarms

| Terraform | Block | CloudFormation | Kind |
|---|---|---|---|
| `module.alarms` -> `aws_cloudwatch_metric_alarm.this` | `cloudwatch-alarm` | 16 `AWS::CloudWatch::Alarm`, listed below | 1:1 |
| `aws_cloudwatch_alarm_mute_rule.night` | component | `NightMuteRule` (`AWS::CloudWatch::AlarmMuteRule`) | 1:1 |

The 16 alarms: `AlarmUnhealthyHosts`, `AlarmHealthyBelowMin`, `AlarmTarget5xx`, `AlarmElb5xx`, `AlarmHistoryDlq`,
`AlarmEventsDlq`, `AlarmQueueAge`, `AlarmWorkerFailed`, `AlarmWorkerHeartbeat`, `AlarmNotifierFailed`, `AlarmTableThrottle`,
`AlarmAtMax`, `AlarmLogsSilent`, `AlarmCreditsLow`, `AlarmNatSwitchErrors`, `AlarmNatSwitchDlq`.

Blocks also declare these alarms, not created here (the `alarms` component owns every alarm):
`aws_cloudwatch_metric_alarm.not_empty` (`sqs-queue`), `aws_cloudwatch_metric_alarm.throttles` (`dynamodb-table`) and
`aws_cloudwatch_metric_alarm.this` (`lambda-function`). `lambda-function` also declares `aws_lambda_alias.live` and
`aws_lambda_event_source_mapping.queue`, not used here.

## Inputs and outputs

Only the names that differ by more than letter case.

| Terraform input or output | CloudFormation parameter, output or SSM parameter |
|---|---|
| `public_subnet_ids` | `PublicSubnetAId`, `PublicSubnetBId` |
| `private_subnet_ids` | `PrivateSubnetAId`, `PrivateSubnetBId` |
| `nat_public_subnet_id`, `public_subnet_id` (switch) | `PublicSubnetAId` |
| `nat_eip_allocation_id`, `eip_allocation_id` | `NatEipAllocationId` |
| `alb_security_group_id`, `app_security_group_id` | `GroupId` of `AlbSecurityGroup` and `InstanceSecurityGroup` (same template) |
| `kms_key_arn` | `KeyArn` |
| `function_name`, `switch_function_name` | `SwitchFunctionName` |
| `dead_letter_queue_name`, `switch_dlq_name` | `SwitchDlqName` |
| `group_name` | `AutoScalingGroupName` |
| `dns_name` | `LoadBalancerDnsName`, SSM `/oecalc/<env>/api-backends/instance/dns-name` |
| `load_balancer_arn_suffix`, `target_group_arn_suffix` | `!GetAtt` full names of `LoadBalancer` and `TargetGroup` |
| `alert_email` (from `SUPPORT_EMAIL`) | `SupportEmail` |
| `artifacts_bucket_name` (from `TG_ARTIFACT_BUCKET`) | `ArtifactsBucketName` |
| `artifact` (switch package: bucket, key, hash) | `CodeUri` of `SwitchFunction` |

## Only in one tool

Terraform:

- `aws_default_security_group.this`: empties the default security group; on the CloudFormation path a pipeline step does it.
- `aws_autoscaling_lifecycle_hook.launch`: holds a new server until it is healthy, instead of the CloudFormation creation and
  update signals ([ADR 0010](adr/0010-instance-refresh-rollout-for-terraform.md)). The pipeline starts the instance refresh.

CloudFormation:

- `NatSwitchCustomResource` (`Custom::NatSwitch`): turns the NAT switch on and off with the stack; the Terraform pipeline calls
  the function itself.
- `InternetGatewayAttachment`: part of `aws_internet_gateway.this` in Terraform.

Not written in Terraform (`prod` only, deployed with CloudFormation):

- `NatGateway`, `NatDefaultRoute`: the always-on outbound path.
- `FlowLogGroup`, `FlowLogRole`, `FlowLog` (`AWS::EC2::FlowLog`): VPC flow log.
- `BackupRole`, `BackupVault`, `BackupPlan`, `BackupSelection` (`AWS::Backup::*`), `BackupJobFailedRule`: table backup and its
  failure rule.
- `AlarmNatPortAllocation`, `AlarmNatPacketsDrop`: NAT gateway alarms.

In both tools the NAT gateway and private default route of `dev` are created by the switch function, outside the stack and the
state. Behavior differences between the two paths are listed in
[architecture.md](architecture.md#accepted-differences-with-cloudformation).
