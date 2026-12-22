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
