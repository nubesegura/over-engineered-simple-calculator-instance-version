# Architecture

Status: `dev` was deployed from these templates and tested end to end on 2026-12-22; `prod` has never been deployed. Statements
below about behaviour describe the templates and code; what that test did not exercise is in the
[known limits](technical.md#known-limits).

Instance backend of the calculator: an internet-facing Application Load Balancer in front of an Auto Scaling group of Graviton
instances, each running the HTTPS API and a history worker. Calculations are published to EventBridge, delivered to an SQS
queue and written by the worker to DynamoDB.

- Functional behaviour: [functional.md](functional.md). Code, delivery and runbook: [technical.md](technical.md).
- Diagrams: AWS components ([PNG](architect_components.png), [draw.io](architect_components.drawio)) and layers
  ([PNG](architect_layers.png), [draw.io](architect_layers.drawio)).
- Animations (open in a browser, offline): [architecture scenarios](architecture-scenarios.html) and
  [GitHub Actions pipelines](workflows-flow-animation.html).
- Decisions: [adr/](adr/).

## Stacks

Region `us-east-2`, one AWS account per environment. Each environment has two root stacks, deployed in this order
([ADR 0009](adr/0009-two-root-stacks.md)); templates under `aws/cloudformation/templates/`:

| Root stack | Template | Nested stacks (logical ID, template) | Changes when |
|---|---|---|---|
| `stk-useast2-oecalc-instance-foundation-<env>` | `root-foundation.yaml` | `DataStack` (`nested/data.yaml`), then `NetworkStack` (`nested/network.yaml`, SAM transform) | rarely |
| `stk-useast2-oecalc-instance-app-<env>` | `root-app.yaml` | `AppStack` (`nested/app.yaml`) | every application deploy |

- CloudFormation generates the names of the nested stacks from the root name and the logical ID. Logical IDs are never renamed.
- There are no exports and no cross-stack imports. Inside the foundation root, `NetworkStack` receives `KeyArn` from
  `DataStack` with `!GetAtt DataStack.Outputs.KeyArn`.
- Between roots, the deploy script reads the foundation outputs and passes them to the app root as typed parameters with the
  same names: `VpcId`, `PublicSubnetAId`, `PublicSubnetBId`, `PrivateSubnetAId`, `PrivateSubnetBId`, `S3EndpointId`,
  `DynamoDbEndpointId`, `NatGatewayId`, `SwitchFunctionName`, `SwitchDlqName`, `KeyArn`, `HistoryTableName`,
  `HistoryTableArn`, `EventBusName`, `EventBusArn`, `HistoryQueueUrl`, `HistoryQueueArn`, `HistoryQueueName`,
  `HistoryDlqName`, `EventsDlqName`, `AlertsTopicArn` (registry: `templates/stacks.json`). `NatGatewayId` holds `none` in dev,
  `SwitchFunctionName` and `SwitchDlqName` hold `none` in prod.
- App root outputs: `SessionDocumentName`, `LoadBalancerDnsName`, `AutoScalingGroupName`, `TargetGroupArn`.
- Static values and the five tags live in `parameters/<env>-us-east-2.json`; each root takes the names it declares.
- Prod protection: the deploy script sets `stack-policy-foundation-prod.json` on the foundation root and
  `stack-policy-data-prod.json` on `DataStack` (no replace or delete of any DynamoDB table, KMS key or backup vault, by
  resource type; on the root, none of `DataStack`). There is no termination protection on the stacks.

## Resource inventory

Naming: `<acronym>-useast2-oecalc-instance[-<descriptor>]-<env>`. The descriptor `instance` is in every name because another
backend of the family uses the same names without it in the same accounts ([ADR 0006](adr/0006-own-vpc-and-instance-descriptor-in-names.md)).
Resources without a name property carry the name in the `Name` tag. Every taggable resource carries `team-owner`,
`project-name`, `app-name=calc-api`, `repo-name` and `env-type`.

### Foundation root: own resource (`root-foundation.yaml`)

| Logical ID | Type | Name | Purpose and settings | Dev / prod |
|---|---|---|---|---|
| `AlertsEmailSubscription` | `AWS::SNS::Subscription` | - | E-mail subscription of the alerts topic to the `SupportEmail` parameter (`NoEcho`); the recipient must confirm | same |

### Foundation root: `DataStack` (`nested/data.yaml`)

| Logical ID | Type | Name | Purpose and settings | Dev / prod |
|---|---|---|---|---|
| `KeyProd`, `KeyDev` | `AWS::KMS::Key` | `kms-useast2-oecalc-instance-<env>` (tag) | Customer managed key for table, queues, topic, backup vault and prod log groups; rotation on; data use only through DynamoDB, SQS, SNS and Backup of this account | prod: `KeyProd`, retained on delete, 30-day window; dev: `KeyDev`, deleted with the stack, 7-day window |
| `KeyAlias` | `AWS::KMS::Alias` | `alias/kms-useast2-oecalc-instance-<env>` | Alias of the key | same |
| `HistoryTable` | `AWS::DynamoDB::Table` | `tb-useast2-oecalc-instance-history-<env>` | Key `id`, index `by-occurred-at`, on-demand, encrypted with the key | prod: PITR 35 days, deletion protection, Contributor Insights |
| `BackupRole` | `AWS::IAM::Role` | `iamr-useast2-oecalc-instance-backup-prod` | Role of AWS Backup, baseline boundary | prod only |
| `BackupVault` | `AWS::Backup::BackupVault` | `bkv-useast2-oecalc-instance-prod` | Vault encrypted with the key, retained on delete | prod only |
| `BackupPlan`, `BackupSelection` | `AWS::Backup::BackupPlan`, `BackupSelection` | `bkp-useast2-oecalc-instance-prod`, `bks-useast2-oecalc-instance-history-prod` | Daily table backup at 05:00 UTC, kept 35 days | prod only |
| `EventBus`, `EventBusPolicy` | `AWS::Events::EventBus`, `EventBusPolicy` | `evb-useast2-oecalc-instance-<env>` | `CalculationPerformed` and `InternalErrorOccurred`; only this account puts events | same |
| `EventArchive` | `AWS::Events::Archive` | `evba-useast2-oecalc-instance-<env>` | Replay of events | 14 / 30 days |
| `CalculationPerformedRule` | `AWS::Events::Rule` | `evr-useast2-oecalc-instance-calc-performed-<env>` | `calculator.core` events to the history queue; 185 attempts or 24 h; events DLQ | same |
| `InternalErrorsRule` | `AWS::Events::Rule` | `evr-useast2-oecalc-instance-internal-errors-<env>` | `calculator.errors` events to the alerts topic; events DLQ | same |
| `BackupJobFailedRule` | `AWS::Events::Rule` | `evr-useast2-oecalc-instance-backup-failed-prod` | Failed, aborted or expired backup, copy and restore jobs to the alerts topic | prod only |
| `HistoryQueue`, `HistoryQueuePolicy` | `AWS::SQS::Queue`, `QueuePolicy` | `sqs-useast2-oecalc-instance-history-<env>` | Worker input; visibility 60 s, retention 4 days, long polling 20 s, redrive after 3 receives; only the calculations rule sends; TLS only | same |
| `HistoryDlq`, `HistoryDlqPolicy` | `AWS::SQS::Queue`, `QueuePolicy` | `sqs-useast2-oecalc-instance-history-dlq-<env>` | Failed messages, 14 days; TLS only | same |
| `EventsDlq`, `EventsDlqPolicy` | `AWS::SQS::Queue`, `QueuePolicy` | `sqs-useast2-oecalc-instance-events-dlq-<env>` | Undeliverable events, 14 days; senders: the rules of this stack and the two default-bus rules of the app stack; TLS only | prod adds the backup rule |
| `AlertsTopic`, `AlertsTopicPolicy` | `AWS::SNS::Topic`, `TopicPolicy` | `sns-useast2-oecalc-instance-alerts-<env>` | Alarms, internal errors, backup failures; encrypted; TLS only | prod adds the backup rule |

### Foundation root: `NetworkStack` (`nested/network.yaml`)

| Logical ID | Type | Name | Purpose and settings | Dev / prod |
|---|---|---|---|---|
| `Vpc` | `AWS::EC2::VPC` | `vpc-useast2-oecalc-instance-<env>` | Own network, IPv4 only | `10.51.0.0/24` / `10.52.0.0/24` |
| `PublicSubnetA`, `PublicSubnetB` | `AWS::EC2::Subnet` | `snet-useast2-oecalc-instance-public-a-<env>`, `...-b-<env>` | Load balancer nodes; NAT gateway in `a`; `/26`, no automatic public IP | same |
| `PrivateSubnetA`, `PrivateSubnetB` | `AWS::EC2::Subnet` | `snet-useast2-oecalc-instance-private-a-<env>`, `...-b-<env>` | Instances; `/26` | same |
| `InternetGateway`, `InternetGatewayAttachment` | `AWS::EC2::InternetGateway`, `VPCGatewayAttachment` | `igw-useast2-oecalc-instance-<env>` | Load balancer and NAT gateway | same |
| `PublicRouteTable`, `PublicDefaultRoute`, `PublicSubnetARouteTableAssociation`, `PublicSubnetBRouteTableAssociation` | route table, route, associations | `rtb-useast2-oecalc-instance-public-<env>` | `0.0.0.0/0` to the internet gateway | same |
| `PrivateRouteTable`, `PrivateSubnetARouteTableAssociation`, `PrivateSubnetBRouteTableAssociation` | route table, associations | `rtb-useast2-oecalc-instance-private-<env>` | Shared by both private subnets | same |
| `S3Endpoint` | `AWS::EC2::VPCEndpoint` (gateway) | `vpce-useast2-oecalc-instance-s3-<env>` | `s3:GetObject` on the Amazon Linux repositories and on the bundle prefix of this environment | same |
| `DynamoDbEndpoint` | `AWS::EC2::VPCEndpoint` (gateway) | `vpce-useast2-oecalc-instance-dynamodb-<env>` | `PutItem`, `GetItem`, `Query` on the history table and its indexes | same |
| `NatEip` | `AWS::EC2::EIP` | `eip-useast2-oecalc-instance-nat-<env>` | Address of the NAT gateway; stays allocated while the dev gateway is off | same |
| `NatGateway`, `NatDefaultRoute` | `AWS::EC2::NatGateway`, `Route` | `nat-useast2-oecalc-instance-prod` | One zonal gateway in AZ a and the private default route ([ADR 0007](adr/0007-nat-gateway-outbound-path-and-dev-night-schedule.md)) | prod only; in dev the switch function creates them outside the stack |
| `FlowLogGroup`, `FlowLogRole`, `FlowLog` | `AWS::Logs::LogGroup`, `IAM::Role`, `EC2::FlowLog` | `lg-useast2-oecalc-instance-flowlogs-prod`, `iamr-useast2-oecalc-instance-flowlogs-prod`, `flog-useast2-oecalc-instance-prod` | All VPC traffic, 10-minute aggregation, 90 days, encrypted with the data key | prod only |
| `SwitchLogGroup` | `AWS::Logs::LogGroup` | `/aws/lambda/fnc-useast2-oecalc-instance-natswitch-dev` | 14 days, default encryption | dev only |
| `SwitchDlq`, `SwitchDlqPolicy` | `AWS::SQS::Queue`, `QueuePolicy` | `sqs-useast2-oecalc-instance-natswitch-dlq-dev` | Failed asynchronous invocations, 14 days, TLS only | dev only |
| `SwitchRole` | `AWS::IAM::Role` | `iamr-useast2-oecalc-instance-natswitch-dev` | Create and delete the tagged NAT gateway, manage the private default route, read stack status; baseline boundary | dev only |
| `SwitchFunction` | `AWS::Serverless::Function` | `fnc-useast2-oecalc-instance-natswitch-dev` | Python 3.14, arm64, 256 MB, 840 s, outside the VPC; actions `on`, `check`, `off`; also the custom resource handler | dev only |
| `SchedulerRole` | `AWS::IAM::Role` | `iamr-useast2-oecalc-instance-natsched-dev` | Invoke the switch, write its DLQ | dev only |
| `NatSwitchCustomResource` | `Custom::NatSwitch` | - | Create = `on`, delete = `off`, update = nothing | dev only |
| `NatOnSchedule`, `NatCheckSchedule`, `NatOffSchedule` | `AWS::Scheduler::Schedule` | `evs-useast2-oecalc-instance-nat-on-dev`, `...-nat-check-dev`, `...-nat-off-dev` | 08:00, 08:15, 22:00 `America/Panama`; retry 2; switch DLQ | dev only |

In both environments the deploy removes every ingress and egress rule of the VPC default security group and tags it
`sgp-useast2-oecalc-instance-default-<env>`.

### App root: `AppStack` (`nested/app.yaml`)

| Logical ID | Type | Name | Purpose and settings | Dev / prod |
|---|---|---|---|---|
| `AlbSecurityGroup` | `AWS::EC2::SecurityGroup` | `sgp-useast2-oecalc-instance-alb-<env>` | In: 443 from the internet. Out: 8443 to the instance group | same |
| `InstanceSecurityGroup`, `InstanceFromAlbIngress` | `AWS::EC2::SecurityGroup`, `SecurityGroupIngress` | `sgp-useast2-oecalc-instance-app-<env>` | In: 8443 from the load balancer group only. Out: TCP 443 | same |
| `InstanceRole`, `InstanceProfile` | `AWS::IAM::Role`, `InstanceProfile` | `iamr-useast2-oecalc-instance-ec2-<env>`, `iamip-useast2-oecalc-instance-ec2-<env>` | Least-privilege runtime role, baseline boundary (the profile type takes no tags) | prod adds X-Ray write |
| `ApiLogGroup`, `WorkerLogGroup`, `SystemLogGroup` | `AWS::Logs::LogGroup` | `lg-useast2-oecalc-instance-api-<env>`, `...-worker-<env>`, `...-system-<env>` | API, worker and bootstrap logs | 14 days, default encryption / 90 days, data key |
| `SessionLogGroup`, `SessionDocument` | `AWS::Logs::LogGroup`, `AWS::SSM::Document` | `lg-useast2-oecalc-instance-session-<env>`, `ssmd-useast2-oecalc-instance-session-<env>` | Session Manager preferences of this backend: transcripts to the log group, idle timeout 20 min | prod: data key and encryption required |
| `WorkerFailedMetricFilter`, `WorkerAliveMetricFilter`, `NotifierFailedMetricFilter` | `AWS::Logs::MetricFilter` | namespace `OecalcInstance` | Failed messages, worker heartbeat, failed error notification | same |
| `LaunchTemplate` | `AWS::EC2::LaunchTemplate` | `lt-useast2-oecalc-instance-<env>` | Amazon Linux 2023 arm64 from the public SSM parameter, IMDSv2 (hop limit 1), no key pair, no public address, encrypted `gp3` 8 GiB, standard credits, user data with bundle key and SHA-256 | `t4g.micro` / `t4g.small` with instance termination protection |
| `AutoScalingGroup` | `AWS::AutoScaling::AutoScalingGroup` | `asg-useast2-oecalc-instance-<env>` | Private subnets, ELB health checks, grace 300 s, warmup 120 s, rolling update one at a time with signals ([ADR 0004](adr/0004-s3-bundle-and-cloudformation-rolling-update.md)) | min 1 max 2 / min 2 max 4 |
| `DrainLifecycleHook` | `AWS::AutoScaling::LifecycleHook` | `asgh-useast2-oecalc-instance-drain-<env>` | 90 s drain of the worker, default `CONTINUE` | same |
| `RequestsPerTargetPolicy`, `CpuTargetPolicy` | `AWS::AutoScaling::ScalingPolicy` | - | Target tracking: 1,000 requests per target and average CPU | CPU 10 % / 20 % |
| `LoadBalancer` | `AWS::ElasticLoadBalancingV2::LoadBalancer` | `alb-useast2-oecalc-instance-<env>` | Internet-facing, IPv4, drop invalid headers, desync `defensive`, idle 60 s, access logs to the shared add-ons bucket under `over-engineered-simple-calculator-instance-version/<env>/` | prod: deletion protection |
| `TargetGroup` | `AWS::ElasticLoadBalancingV2::TargetGroup` | `tg-useast2-oecalc-instance-<env>` | HTTPS 8443, check `GET /api/instance/v1/health` every 10 s, 2/2, deregistration 30 s ([ADR 0005](adr/0005-self-signed-target-certificates.md)) | same |
| `HttpsListener` | `AWS::ElasticLoadBalancingV2::Listener` | - | 443, `ELBSecurityPolicy-TLS13-1-2-2021-06`, shared certificate; no port 80 ([ADR 0001](adr/0001-public-alb-edge-with-token-verified-in-the-api.md)) | same |
| `WebAclAssociation` | `AWS::WAFv2::WebACLAssociation` | - | Association supported through the `WebAclArn` parameter (IB-03) | same |
| `ApiDnsNameParameter`, `ApiHostedZoneIdParameter` | `AWS::SSM::Parameter` | `/oecalc/<env>/api-backends/instance/dns-name`, `.../hosted-zone-id` | Alias target read by shared-resources | same |
| `AlarmUnhealthyHosts`, `AlarmHealthyBelowMin`, `AlarmTarget5xx`, `AlarmElb5xx` | `AWS::CloudWatch::Alarm` | `alrm-useast2-oecalc-instance-{unhealthy-hosts,healthy-below-min,target-5xx,elb-5xx}-<env>` | Load balancer and target health | same |
| `AlarmHistoryDlq`, `AlarmEventsDlq`, `AlarmQueueAge` | `AWS::CloudWatch::Alarm` | `...-{history-dlq,events-dlq,queue-age}-<env>` | Queues | same |
| `AlarmWorkerFailed`, `AlarmWorkerHeartbeat`, `AlarmNotifierFailed`, `AlarmLogsSilent` | `AWS::CloudWatch::Alarm` | `...-{worker-failed,worker-heartbeat,notifier-failed,logs-silent}-<env>` | Worker, notification and log delivery | same |
| `AlarmTableThrottle`, `AlarmAtMax`, `AlarmCreditsLow` | `AWS::CloudWatch::Alarm` | `...-{table-throttle,at-max,credits-low}-<env>` | Table throttling, group at maximum, lowest CPU credit balance of the group below 5 for 60 minutes | same |
| `AlarmNatPortAllocation`, `AlarmNatPacketsDrop` | `AWS::CloudWatch::Alarm` | `...-{nat-port-alloc,nat-packets-drop}-prod` | NAT gateway | prod only |
| `AlarmNatSwitchErrors`, `AlarmNatSwitchDlq` | `AWS::CloudWatch::Alarm` | `...-{natswitch-errors,natswitch-dlq}-dev` | NAT switch | dev only |
| `NightMuteRule` | `AWS::CloudWatch::AlarmMuteRule` | `almr-useast2-oecalc-instance-night-dev` | 22:00 for 10 h 20 min `America/Panama`; mutes `logs-silent`, `worker-heartbeat`, `worker-failed`, `notifier-failed`, `target-5xx` | dev only |
| `LaunchFailedRule` | `AWS::Events::Rule` | `evr-useast2-oecalc-instance-launch-failed-<env>` | Unsuccessful launch or termination to the alerts topic | same |
| `DeployFailedRule` | `AWS::Events::Rule` | `evr-useast2-oecalc-instance-deploy-failed-<env>` | Rollback of the app root or its nested stack to the alerts topic | same |

Each alarm notifies the alerts topic on `ALARM` and `OK`: 16 per environment.

## Delta 2026-12-23: Terraform + Terragrunt units for dev (planned)

Nothing in this section is built yet. It adds a second deploy path for `dev`, selected with `IAC_TOOL=terraform`; the tables
above stay the source of every value and `prod` stays on CloudFormation. The rollout is decided in
[ADR 0010](adr/0010-instance-refresh-rollout-for-terraform.md) (accepted). Both paths use the same names, so they never exist
together in `dev`.

Six Terragrunt units call components of this repository (`aws/terraform/components/<unit>`), and the components call blocks of
`nubesegura/nubesegura-terraform-modules` pinned with `?ref=vX.Y.Z` and a recorded commit. Units exchange values only through
`dependency`. State: account state bucket (name from SSM `/addons/org/tfstate/bucket-name`), key prefix
`over-engineered-simple-calculator-instance-version/dev/<unit>/`, native lock file. Baseline items are read, never created: state,
artifacts and load balancer log buckets, permissions boundary, deploy role, certificate parameter.

Apply order: network, data, nat-scheduler, NAT on, edge, compute, server replacement, alarms. Destroy: NAT off, then the reverse.

### Units and resources (dev)

Names below omit the prefix `<acronym>-useast2-oecalc-instance-` and the suffix `-dev` when they follow the pattern.

| Unit | Resources and names | Block (first tag that fits) |
|---|---|---|
| network | VPC `10.51.0.0/24`, 2 public and 2 private `/26` subnets, internet gateway, 2 route tables, public route, NAT Elastic IP `eip-...-nat`, S3 gateway endpoint, default security group without rules | `vpc` (v0.4.0) |
| network | Security groups `sgp-...-alb` and `sgp-...-app`, one resource per rule | `security-group` x2 (v0.4.0) |
| network | S3 endpoint policy (`aws_vpc_endpoint_policy`); DynamoDB gateway endpoint `vpce-...-dynamodb` with its policy | single resources |
| data | Key and alias `alias/kms-useast2-oecalc-instance-dev` | `kms-key` (v0.4.0) |
| data | Table `tb-...-history`, index `by-occurred-at`, no throttle alarms of its own | `dynamodb-table` (release 1) |
| data | Bus `evb-useast2-oecalc-instance-dev`, bus policy, archive `evba-...` 14 days | `event-bus` (release 1) |
| data | Rules `evr-...-calc-performed`, `evr-...-internal-errors` | `eventbridge-rule` x2 (v0.4.0) |
| data | Queues `sqs-...-history`, `sqs-...-history-dlq`, `sqs-...-events-dlq` | `sqs-queue` x3 (v0.4.0); redrive allow policies are single resources |
| data | Topic `sns-...-alerts`, policy, e-mail subscription | `sns-topic` (v0.4.0) |
| nat-scheduler | Function `fnc-...-natswitch`, role `iamr-...-natswitch`, log group; dead-letter queue `sqs-...-natswitch-dlq` | `lambda-function`, `sqs-queue` (v0.4.0); async retry limits are a single resource |
| nat-scheduler | Schedules `evs-...-nat-on` 08:00 and `evs-...-nat-off` 22:00, role `iamr-...-nat-schedules` | `nat-scheduler` (v0.4.0) |
| nat-scheduler | Schedule `evs-...-nat-check` 08:15, enabled and disabled together with the other two | single resource |
| edge | `alb-useast2-oecalc-instance-dev`, listener 443, target group `tg-useast2-oecalc-instance-dev` (HTTPS 8443) | `alb` (v0.4.0) |
| edge | SSM `/oecalc/dev/api-backends/instance/{dns-name,hosted-zone-id}` | single resources |
| compute | Role `iamr-...-ec2`, profile `iamip-...-ec2`; log groups `lg-...-{api,worker,system,session}`; 3 metric filters; session document `ssmd-...-session` | single resources |
| compute | Launch template `lt-useast2-oecalc-instance-dev`, group `asg-useast2-oecalc-instance-dev`, hooks `asgh-...-launch` and `asgh-...-drain`, 2 scaling policies | `ec2-autoscaling` (release 2) |
| compute | Rules `evr-...-launch-failed`, `evr-...-deploy-failed` | `eventbridge-rule` x2 (v0.4.0) |
| alarms | The 16 dev alarms `alrm-...-<x>` | `cloudwatch-alarm` (release 1) |
| alarms | Mute rule `almr-...-night` | single resource (provider 6.41.0 or later) |

The NAT gateway and the private default route are created and removed by the switch function, outside the state, as today.
The five mandatory tags come from the provider `default_tags`; the group and the launch template pass them explicitly to the
servers, volumes and network interfaces, which do not inherit them.

### Rollout

1. The launch hook holds a new server for up to 600 s. The bootstrap answers `CONTINUE` when the local health check returns 200
   and `ABANDON` on an error. The server registers in the target group only after the hook ends.
2. If no answer arrives (at night there is no outbound path), the default result is `CONTINUE` and the load balancer health check
   decides, so healthy servers are not replaced in a loop.
3. Terraform creates the launch template version but does not move the group to it. The pipeline starts the instance refresh with
   that version as desired configuration, 100 % minimum healthy and automatic rollback, and waits for the result.
4. The saved configuration of the group changes only when the refresh succeeds. On a failure, or after 15 minutes, the pipeline
   returns to the previous version, waits for it and ends red. The old server keeps answering while it is healthy; servers that the
   group adds or replaces during the refresh already use the new version.
5. The pipeline does not start a replacement while the group is at its maximum size. Way out: wait for the scale-in and run the
   deployment again. If the load does not go down, a commit raises the dev maximum by one (it is applied before the replacement).
6. If the job stops halfway, nothing enforces the 15 minutes: the refresh ends alone, or retries for up to one hour and rolls
   back. The next Deploy DEV or Destroy DEV finds the active refresh before it changes `compute` and stops. Runbook:
   `aws autoscaling describe-instance-refreshes --auto-scaling-group-name asg-useast2-oecalc-instance-dev`; if it is still active,
   `aws autoscaling rollback-instance-refresh` with the same group; wait for `RollbackSuccessful` and run the workflow again. Two runs
   never overlap: both workflows share the concurrency group `iac-dev`.

The switch function is packaged as in the container version: the pipeline zips the `sam build` output with fixed times and order,
and uploads it before the apply to `over-engineered-simple-calculator-instance-version/sam/dev/nat-scheduler/<sha256>.zip` in the artifacts
bucket, outside the prefix that the servers read.

### Accepted differences with CloudFormation

Tool and structure:

1. Root and nested stacks, outputs and stack policies become units, `dependency` values and the check of the saved plan (no
   delete, replace or forget). The security groups live in `network` and the e-mail subscription in `data`.
2. No custom resource: the pipeline calls the switch function. Its stack guards find no stack and do not act; deployments stay
   refused from 21:50 to 22:10.
3. The switch package is a zip named by its SHA-256 instead of a SAM package; same `sam build` output.

Rollout:

4. Launch hook and instance refresh started by the pipeline, instead of a rolling update with signals. The server role loses
   `cloudformation:SignalResource` and `elasticloadbalancing:DescribeTargetHealth`.
5. Health check grace of 60 s instead of 300 s: it starts after the hook and must end before the 120 s warm-up.
6. Scaling and health replacements stay active during a replacement (CloudFormation suspends them), and servers launched then use the
   new version. If it is bad, that capacity is missing until the return; if the only old server fails meanwhile, the API is down.
7. A bad version turns the job red at 15 minutes plus the return, not at the first failure signal.
8. No replacement starts with the group at its maximum size; CloudFormation deploys in that state.
9. If the job stops halfway, a bad version can keep retrying for up to one hour before the automatic return.
10. `deploy-failed` listens to the refresh events of the group (`Failed`, `Rollback Started`, `Rollback Failed`), not to stack events.

Resources and permissions:

11. The switch dead-letter queue uses the data key instead of the SQS managed key.
12. The scheduler role is `iamr-...-nat-schedules` (was `natsched`), shared by the three schedules and trusted only from the default
    schedule group. The three schedules drop an event after 1 hour (was 24 hours) and have other descriptions.
13. The switch role has the shared NAT statements: deletion is limited by three tags (`Name`, `repo-name`, `env-type`) and no longer by
    `project-name`; it does not describe subnets or addresses. Its inline policy has another name.
14. The key and topic policies accept alarms of the whole account, not only those named `alrm-...-instance-*`.
15. The key policy follows the shared block: administration uses `kms:Create*` and adds `kms:RotateKeyOnDemand`. `kms:Create*` includes
    `kms:CreateGrant` without a condition for the key administrators; only the usage statement limits grants to the services of the
    workload. The key has no CloudWatch Logs statement, because no `dev` log group uses it. Without TLS the queues deny every action,
    not a list of six. Statement ids change and the topic policy gains an `Id`.
16. The default security group is emptied by a resource, not by a pipeline step, and loses its `Name` tag.
17. The application security groups gain a `Name` tag, and the switch function and its role have other or no descriptions.
18. Queues keep the default receive wait of 0 s; the worker already asks for long polling in each call.
19. `at-max` uses the minimum of each 5-minute period, so it means 15 continuous minutes at the maximum. Normal replacements do
    not fire it. The other 15 alarms are equal.

Decisions for prod (backup, flow log, protections) are not part of this delta.

## Other repositories

Read by this repository (never created here):

| Item | Owner | Use |
|---|---|---|
| SSM `/oecalc/<env>/api-certificate-arn` | shared-resources | Listener certificate (resolved by CloudFormation; the deploy checks it is `ISSUED`) |
| SSM `/addons/org/sam-artifacts/bucket-name` and its bucket | account add-ons | Read at run time by the deploy script: nested templates and switch function under `<repo>/sam/<env>/`, instance bundle under `<repo>/<env>/` |
| SSM `/addons/org/elb-logs/bucket-name` and its bucket | account add-ons | Load balancer access logs; encryption, access rules and retention (90 days on 2026-12-22) are set there; this repository never empties it |
| `iamp-useast2-baseline-boundary-org` | accounts baseline | Permissions boundary of every role |
| Cognito user pool and app client | webpage | Issuer, keys and audience of the ID token |
| Deploy role (GitHub OIDC) | accounts baseline | `ROLE_ARN` of each GitHub environment |

Published for other repositories: `/oecalc/<env>/api-backends/instance/dns-name` and `.../hosted-zone-id`. shared-resources
publishes the weighted alias `alias-api-instance` of the API host name from them in its DNS contract (weight variable
`API_WEIGHT_INSTANCE`). The Route 53 record itself is added, changed and removed in the DNS repository, through its records file
of this project (pull request, plan, apply).

## External dependencies

Status as of 2026-12-22, after the first dev deployment.

| Dependency | Status |
|---|---|
| shared-resources: backend name `instance` registered | Merged and deployed in dev on 2026-12-22; prod pending |
| shared-resources: certificate parameter | Exists in dev and prod |
| Accounts baseline and add-ons (deploy role, boundary, artifacts bucket parameter) | Proven by the dev deployment of 2026-12-22; prod pending |
| Add-ons shared load balancer log bucket | Dev: parameter and bucket policy read on 2026-12-22; prod not checked |
| GitHub environments `dev` and `prod` (secret and variable names) | Dev values proven by the deployment of 2026-12-22; prod pending |
| Webpage: Cognito identifiers of the environment | Dev proven by the authenticated end-to-end test of 2026-12-22; prod pending |
| DNS alias for this backend | Dev record created and given the traffic on 2026-12-22 (DNS repository); prod pending |

## Cost drivers (`us-east-2`, on-demand)

Dev estimate (2026-12-22 price list): 1.93 USD/day, 58.67 USD/month; prod about 98 USD/month. These are estimates: the measured
cost is pending. The quantities below are design assumptions.

| Driver | Dev | Prod |
|---|---|---|
| Application Load Balancer (hours and LCU) | 1, 730 h | 1, 730 h |
| Public IPv4 of the load balancer | 2 | 2 |
| NAT gateway, zonal | about 426 h (08:00-22:00) | 730 h |
| Elastic IP of the NAT gateway (billed attached or idle) | 1 | 1 |
| NAT data processing (S3 and DynamoDB bypass it) | about 2 GB | about 5 GB, plus 1-2 GB cross-AZ |
| EC2, Linux arm64, standard credits | 1 x `t4g.micro` (to 2) | 2 x `t4g.small` (to 4) |
| EBS `gp3` | 1 x 8 GiB | 2 x 8 GiB |
| KMS key | 1 | 1 |
| CloudWatch alarms (own plus target tracking) | 16 + 4 | 16 + 4 |
| CloudWatch Logs | 14 days | 90 days, plus flow logs |
| X-Ray traces | none | about 5 % of requests |
| DynamoDB, SQS, EventBridge, SNS | per request | per request, plus PITR, Contributor Insights and backups |
| Dev NAT switch (function, 3 schedules, DLQ, mute rule) | cents | none |

Monthly caps: dev USD 80, prod USD 115. Typical prod use (2 instances) was estimated near USD 98; a full month at 4 instances
is about USD 124, above the cap (`at-max` mails first). Nested stacks add no billed resource.
