# Architecture

Status: built in the repository, not deployed yet. The templates `aws/cloudformation/templates/network.yaml`, `data.yaml` and
`app.yaml` are in the repository as three stacks per environment (`stk-useast2-oecalc-instance-network-<env>`,
`stk-useast2-oecalc-instance-data-<env>`, `stk-useast2-oecalc-instance-app-<env>` in `aws/cloudformation/samconfig.toml`), linked
by exports (App imports 21 of the 24 exports of Network and Data), together with the instance assets (`aws/instance/`), the API,
worker and NAT switch code (`core/`, `aws/src/`) and the CI gates (`.github/workflows/ci.yml`, `aws-ci.yml`). Planned, not in the
repository yet: the deploy and destroy workflows and the root stack with nested stacks of ADR 0008 (`root.yaml`); the
inventory below describes the three stacks as built and keeps the root stack as a planned section. Design revision 3 approved
2026-11-13; ADR 0008 accepted 2026-11-16 (revision 5 of the design review). Diagrams: `docs/architect_components.drawio`
(AWS components) and `docs/architect_layers.drawio` (layers), with PNG exports next to them. Decisions: `docs/adr/`.
Scenario animation (open in a browser; works offline): [architecture-scenarios.html](architecture-scenarios.html).
GitHub Actions pipelines (open in a browser; works offline): [workflows-flow-animation.html](workflows-flow-animation.html).
Custom rules scan (`.github/workflows/custom-rules-scan.yml`): a separate workflow on pushes and pull requests to develop and main that checks out the private organization custom Checkov rules at a pinned commit (v1.2.1) and scans `aws/` with the controls of the target environment (develop = dev, main = prod); no other workflow depends on it.

## Resource inventory

Region `us-east-2`, environments `dev` and `prod` (one AWS account each). Naming: `<acronym>-useast2-oecalc-instance[-<descriptor>]-<env>`.
The descriptor `instance` is in every name because the `sls` backend already uses `oecalc` names without a descriptor
(`tb-useast2-oecalc-history-<env>`, `evb-useast2-oecalc-<env>`, `alias/kms-useast2-oecalc-<env>`) in the same accounts and
regions; the constitution example `tb-useast2-oecalc-history-dev` would collide with it (ADR 0006).
Resources without a name property carry the name in the `Name` tag. Every taggable resource carries the five mandatory tags
(`team-owner`, `project-name`, `app-name=calc-api`, `repo-name`, `env-type`); the launch template propagates them to
instances, volumes and network interfaces (`TagSpecifications`), the Auto Scaling group with `PropagateAtLaunch`.

Stack layers (one SAM/CloudFormation template each under `aws/cloudformation/templates/`, deployed as three separate stacks per
environment with `sam deploy --config-env <env>-us-east-2-<stack>`, `aws/cloudformation/samconfig.toml`; parameter files
`aws/cloudformation/parameters/<env>/us-east-2/<stack>.json`; deploy-time values added by the workflow):

| Layer | Owner | Stack |
|---|---|---|
| Account baseline | `nubesegura-accounts-baseline`, `nube-segura-account-addons` | GitHub OIDC and deploy role, permissions boundary, artifacts bucket, Session Manager preferences document; regional web ACL later (IB-03) |
| Network | this repository | `stk-useast2-oecalc-instance-network-<env>` (`network.yaml`, SAM transform), deployed first and deleted last |
| Data and messaging | this repository | `stk-useast2-oecalc-instance-data-<env>` (`data.yaml`), after the network stack (it imports nothing) |
| Compute, API and edge | this repository | `stk-useast2-oecalc-instance-app-<env>` (`app.yaml`), last; imports from both, deleted first (the load balancer and the Auto Scaling group share the target group, so they stay in one stack) |
| DNS | `over-engineered-simple-calculator-shared-resources` | weighted alias record of `api.<web domain>` (reads the two published parameters) |

Every stack: capabilities `CAPABILITY_NAMED_IAM`, the five mandatory tags as stack tags, templates packaged to
`over-engineered-simple-calculator-instance-version/sam/<env>/<stack>/` of the artifacts bucket (outside the `<env>/` prefix the
instances read). Delete order by hand: app, data, network (an export in use blocks the producer's deletion).

Wiring (exports `<stack name>-<Output>`, read by `app.yaml` with `Fn::ImportValue` and a name built from `RegionCode` and
`EnvType`). The two producers declare 24 exports; App imports 21 of them:

| From | Exports | Imported by `app.yaml` |
|---|---|---|
| Data (12 exports, all unconditional) | `KeyArn`, `HistoryTableName`, `HistoryTableArn`, `EventBusName`, `EventBusArn`, `HistoryQueueUrl`, `HistoryQueueArn`, `HistoryQueueName`, `HistoryDlqName`, `EventsDlqName`, `AlertsTopicArn` | yes (11) |
| Data | `KeyAliasName` | no |
| Network (12 exports: 9 unconditional) | `VpcId`, `PublicSubnetAId`, `PublicSubnetBId`, `PrivateSubnetAId`, `PrivateSubnetBId`, `S3EndpointId`, `DynamoDbEndpointId` | yes (7) |
| Network | `PrivateRouteTableId`, `NatEipAllocationId` | no |
| Network, prod only | `NatGatewayId` | yes, by the two prod NAT alarms only |
| Network, dev only (2) | `SwitchFunctionName`, `SwitchDlqName` | yes, by the two dev switch alarms only |

Per environment the network stack exports 10 values in prod and 11 in dev, so App imports 19 in prod and 20 in dev. Data imports
nothing from Network: the DynamoDB endpoint policy builds the table name, and the data stack's DLQ and topic policies build the
names of the two default-bus rules of the app stack (no cycle). Consequence of this wiring: the prod flow log group cannot use
the key of the data stack (DEV-12, open).

### Root stack (`root.yaml`): planned (ADR 0008), not built

Not in the repository: no `root.yaml`, no root parameter file and no root samconfig section exist. Kept here as the accepted plan
of ADR 0008; when it is built, these rows replace the three-stack wiring above.

| Resource | Type | Planned name | Purpose | Dev / prod differences | Cost note |
|---|---|---|---|---|---|
| Root stack | (deployed by `sam deploy`) | `stk-useast2-oecalc-instance-<env>` | The only stack deployed or deleted; tags of the five mandatory keys propagate to nested stacks and resources; capabilities `CAPABILITY_NAMED_IAM`, `CAPABILITY_AUTO_EXPAND`; packaged to `<repo>/sam/<env>/` of the artifacts bucket | none: no termination protection or stack policy in prod (owner decision 2026-11-16, accepted risk G17) | free |
| Data nested stack | `AWS::CloudFormation::Stack` | logical ID `Data` | `data.yaml`, created first; parameters from the root file plus `SupportEmail` (NoEcho in root and nested) | none | free |
| Network nested stack | `AWS::CloudFormation::Stack` | logical ID `Network` | `network.yaml`, after `Data`; would receive `KeyArn` (prod flow log group, closes DEV-12) and `RootStackName` | none | free |
| App nested stack | `AWS::CloudFormation::Stack` | logical ID `App` | `app.yaml`, after both; would receive every current import as a parameter (`!GetAtt <Nested>.Outputs.<Name>`), plus `RootStackName` and the deploy-time values | none | free |

Nested stack names would be generated by CloudFormation (accepted deviation DEV-13, design review G16). None of the parameters
`KeyArn` or `RootStackName` exists in the current templates.

### Network stack (`network.yaml`)

| Resource | Type | Name in the template (`<env>` = dev / prod) | Purpose | Dev / prod differences | Cost note |
|---|---|---|---|---|---|
| VPC | `AWS::EC2::VPC` | `vpc-useast2-oecalc-instance-<env>` (Name tag) | Own network, IPv4 only; DNS support and hostnames on | dev `10.51.0.0/24`, prod `10.52.0.0/24` (register in the IP plan) | free |
| Public subnets (2) | `AWS::EC2::Subnet` | `snet-useast2-oecalc-instance-public-a-<env>`, `...-public-b-<env>` | Load balancer nodes and the NAT gateway (a); `/26`, no auto-assigned public IP, no instances | same | free |
| Private subnets (2) | `AWS::EC2::Subnet` | `snet-useast2-oecalc-instance-private-a-<env>`, `...-private-b-<env>` | Instances; `/26` | same | free |
| Internet gateway | `AWS::EC2::InternetGateway` + attachment | `igw-useast2-oecalc-instance-<env>` | Internet-facing load balancer and NAT gateway; routed only from the public subnets | same | free |
| Elastic IP | `AWS::EC2::EIP` | `eip-useast2-oecalc-instance-nat-<env>` (Name tag) | Public address of the NAT gateway; stays allocated in dev at night | same | public IPv4 730 h |
| NAT gateway | `AWS::EC2::NatGateway` (prod); created by the switch function (dev) | `nat-useast2-oecalc-instance-<env>` (Name tag) | Zonal, public subnet a; outbound for AWS APIs and Cognito keys (ADR 0007) | prod always on (stack), one gateway only (accepted deviation DEV-07); dev 08:00-22:00 America/Panama, outside the stack | hours + GB processed |
| Route tables (2) | `AWS::EC2::RouteTable` + routes + associations | `rtb-useast2-oecalc-instance-public-<env>`, `rtb-useast2-oecalc-instance-private-<env>` | Public: `0.0.0.0/0` to the internet gateway. Private (both subnets): `0.0.0.0/0` to the NAT gateway, S3 and DynamoDB prefix lists to the gateway endpoints | dev default route created and deleted by the switch | free |
| Gateway endpoints (2) | `AWS::EC2::VPCEndpoint` (Gateway) | `vpce-useast2-oecalc-instance-s3-<env>`, `vpce-useast2-oecalc-instance-dynamodb-<env>` | S3 (bundle, Amazon Linux repositories) and DynamoDB (team rule) off the NAT gateway; policies limit S3 to `s3:GetObject` on the bundle prefix `<repo>/<env>/` of the artifacts bucket (deploy-time `ArtifactsBucketName`) and the Amazon Linux repository bucket (parameter file), DynamoDB to `PutItem`/`GetItem`/`Query` on the history table and its indexes (name built, not imported) | same | free |
| NAT switch function | `AWS::Serverless::Function` | `fnc-useast2-oecalc-instance-natswitch-dev` | Python 3.14, arm64, 128 MB, timeout 840 s, outside the VPC, JSON logs, no reserved concurrency; idempotent actions `on`, `check`, `off` (ADR 0007); also the custom resource handler | dev only | cents |
| Switch log group | `AWS::Logs::LogGroup` | `/aws/lambda/fnc-useast2-oecalc-instance-natswitch-dev` | 14 days, default encryption | dev only | cents |
| Switch role | `AWS::IAM::Role` | `iamr-useast2-oecalc-instance-natswitch-dev` | Create/delete one NAT gateway (scoped by `Name`, `repo-name`, `project-name`, `env-type` tags), create/replace/delete one route, describe, `DescribeStacks` on `stk-useast2-oecalc-instance-network-dev` and `stk-useast2-oecalc-instance-app-dev` (variables `NETWORK_STACK_NAME`, `APP_STACK_NAME`); DLQ send; logs; baseline boundary (design review 3.11) | dev only | free |
| Switch DLQ | `AWS::SQS::Queue` + policy | `sqs-useast2-oecalc-instance-natswitch-dlq-dev` | Failed asynchronous invocations, 14 days, SSE-SQS, TLS-only | dev only | cents |
| Schedules (3) | `AWS::Scheduler::Schedule` | `evs-useast2-oecalc-instance-nat-on-dev` (`cron(0 8 * * ? *)`), `evs-useast2-oecalc-instance-nat-check-dev` (`cron(15 8 * * ? *)`), `evs-useast2-oecalc-instance-nat-off-dev` (`cron(0 22 * * ? *)`) | Time zone `America/Panama`, flexible window off, retry 2, DLQ above; `DependsOn` the custom resource so they are deleted first | dev only | free tier |
| Scheduler role | `AWS::IAM::Role` | `iamr-useast2-oecalc-instance-natsched-dev` | `lambda:InvokeFunction` on the switch, `sqs:SendMessage` on its DLQ | dev only | free |
| Switch custom resource | `Custom::NatSwitch` | - | Create = on, delete = off and wait, update = no-op (constant physical id); `ServiceTimeout` 900 s; `DependsOn` subnets, Elastic IP, private route table, internet gateway attachment and gateway endpoints | dev only | free |
| Flow log + group + role | `AWS::EC2::FlowLog`, `AWS::Logs::LogGroup`, `AWS::IAM::Role` | `flog-useast2-oecalc-instance-prod` (Name tag), group `lg-useast2-oecalc-instance-flowlogs-prod`, role `iamr-useast2-oecalc-instance-flowlogs-prod` | VPC flow logs (VPC-01), all traffic, 10-minute aggregation, 90 days. The group has no `KmsKeyId`: default encryption, because the key lives in the data stack, deployed after this one (open deviation DEV-12, requirement 10.6; ADR 0008 would close it). Role: write to this group only, `aws:SourceAccount`/`aws:SourceArn` trust, baseline boundary | prod only | logs ingestion, small |
| Default security group | (pipeline step, planned) | - | All rules removed after each deployment (VPC-02); the deploy workflow is not in the repository yet, so nothing removes them today | same | free |

### Data and messaging stack (`data.yaml`)

| Resource | Type | Name in the template | Purpose | Dev / prod differences | Cost note |
|---|---|---|---|---|---|
| KMS key + alias | `AWS::KMS::Key` (two conditional resources, `KeyProd` / `KeyDev`, one per environment), `AWS::KMS::Alias` | `alias/kms-useast2-oecalc-instance-<env>` (key Name tag `kms-useast2-oecalc-instance-<env>`) | Customer managed key for table, queues, topic, backup vault and the three prod app log groups; rotation on; data use only through DynamoDB, SQS, SNS and Backup of this account (KMS-03) | deletion window 7 / 30 days (rule asserts 30 in prod); prod key retained on stack deletion and its policy also allows CloudWatch Logs for `lg-useast2-oecalc-instance-*-prod`; dev key deleted with the stack | USD 1 per month + requests |
| History table | `AWS::DynamoDB::Table` | `tb-useast2-oecalc-instance-history-<env>` | Calculation records, layout of `sls` (`id`, GSI `by-occurred-at`); on-demand; CMK | prod: PITR 35 days, deletion protection, Contributor Insights | on-demand, cents |
| Event bus + policy | `AWS::Events::EventBus`, `AWS::Events::EventBusPolicy` | `evb-useast2-oecalc-instance-<env>` | `CalculationPerformed` and `InternalErrorOccurred`; policy allows only this account | same | per event, cents |
| Event archive | `AWS::Events::Archive` | `evba-useast2-oecalc-instance-<env>` | Replay of calculation events | 14 / 30 days | cents |
| Rule: calculations | `AWS::Events::Rule` | `evr-useast2-oecalc-instance-calc-performed-<env>` | `calculator.core` / `CalculationPerformed` to the history queue; retry 185 attempts or 24 h; events DLQ | same | free |
| Rule: internal errors | `AWS::Events::Rule` | `evr-useast2-oecalc-instance-internal-errors-<env>` | `calculator.errors` / `InternalErrorOccurred` to the alerts topic; retry 185 attempts or 24 h; events DLQ | same | free |
| Rule: backup failed (default bus) | `AWS::Events::Rule` | `evr-useast2-oecalc-instance-backup-failed-prod` | `aws.backup` backup, copy and restore job state changes `FAILED`, `ABORTED`, `EXPIRED` to the alerts topic; retry 185 attempts or 24 h; events DLQ | prod only | free |
| History queue | `AWS::SQS::Queue` + policy | `sqs-useast2-oecalc-instance-history-<env>` | Worker input; visibility 60 s, retention 4 days, long polling 20 s, redrive after 3 receives, never a DLQ itself; CMK; policy: only the calculations rule sends, TLS-only | same | per request, cents |
| History DLQ | `AWS::SQS::Queue` + policy | `sqs-useast2-oecalc-instance-history-dlq-<env>` | Poison or failed messages, 14 days; DLQ of the history queue only; CMK; TLS-only | same | cents |
| Events DLQ | `AWS::SQS::Queue` + policy | `sqs-useast2-oecalc-instance-events-dlq-<env>` | Undeliverable events of the event rules, 14 days; CMK; TLS-only; senders: the two bus rules, the prod backup rule and the two default-bus rules of the app stack (named, not imported) | prod adds the backup rule | cents |
| Alerts topic | `AWS::SNS::Topic` + policy + email subscription | `sns-useast2-oecalc-instance-alerts-<env>` | Alarms, internal errors, backup failures (prod), launch and rollout failures to `SupportEmail` (NoEcho deploy-time parameter from the `SUPPORT_EMAIL` secret; confirmation required); CMK; TLS-only policy | prod adds the backup rule as publisher | cents |
| Backup vault, plan, selection, role | `AWS::Backup::BackupVault`, `BackupPlan`, `BackupSelection`, `AWS::IAM::Role` | `bkv-useast2-oecalc-instance-prod`, `bkp-useast2-oecalc-instance-prod`, selection `bks-useast2-oecalc-instance-history-prod`, role `iamr-useast2-oecalc-instance-backup-prod` | Daily table backup at 05:00 UTC (start window 60 min, completion 180 min), kept 35 days (DDB-10, requirement 10.8); vault encrypted with the key and retained on stack deletion | prod only | storage of a few MB |

### Compute, API and edge stack (`app.yaml`)

| Resource | Type | Name in the template | Purpose | Dev / prod differences | Cost note |
|---|---|---|---|---|---|
| Load balancer security group | `AWS::EC2::SecurityGroup` | `sgp-useast2-oecalc-instance-alb-<env>` | In: TCP 443 from `0.0.0.0/0`. Out: TCP 8443 to the instance group | same | free |
| Instance security group + ingress rule | `AWS::EC2::SecurityGroup`, `AWS::EC2::SecurityGroupIngress` | `sgp-useast2-oecalc-instance-app-<env>` | In: TCP 8443 from the load balancer group only (separate ingress resource, no inline rule). Out: TCP 443 to `0.0.0.0/0` (NAT gateway and gateway endpoints; accepted deviation DEV-08) | same | free |
| Instance role + profile | `AWS::IAM::Role`, `AWS::IAM::InstanceProfile` | `iamr-useast2-oecalc-instance-ec2-<env>`, `iamip-useast2-oecalc-instance-ec2-<env>` | Least privilege (design review 3.11): adds `CompleteLifecycleAction` on the group, `DescribeTargetHealth`, `aws:SourceVpce` on S3/DynamoDB, writes to the session log group (`SessionLogGroupName` parameter), `SignalResource` on this stack, KMS only through SQS and DynamoDB; baseline permissions boundary; 1 h sessions; the instance profile type takes no tags | prod adds X-Ray write (traces) | free |
| Log groups (3) | `AWS::Logs::LogGroup` | `lg-useast2-oecalc-instance-api-<env>`, `...-worker-<env>`, `...-system-<env>` | API, worker and bootstrap/agent logs | 14 / 90 days; prod CMK (imported `KeyArn`, requirement 10.6), dev default encryption (DEV-10) | ingestion and storage, small |
| Metric filters (3) | `AWS::Logs::MetricFilter` | - | Worker `outcome=failed`, worker heartbeat (`alive` line every 60 s), `ERROR_NOTIFIER_FAILED` | same | free |
| Launch template | `AWS::EC2::LaunchTemplate` | `lt-useast2-oecalc-instance-<env>` | AL2023 arm64 from the public SSM parameter, IMDSv2 (hop limit 1), no key pair, credit specification `standard`, network interface 0 with `AssociatePublicIpAddress` false and the instance group, root `gp3` 8 GiB encrypted and deleted on termination, user data with the bundle key, its SHA-256, the Cognito ids and the imported table, bus and queue names (no secrets); instances, volumes and interfaces tagged `ec2-...`/`ebs-...` | dev `t4g.micro`, prod `t4g.small`; prod termination protection | see instances |
| Auto Scaling group | `AWS::AutoScaling::AutoScalingGroup` | `asg-useast2-oecalc-instance-<env>` | Private subnets in 2 AZs, ELB health checks, grace 300 s, warmup 120 s, `MetricsCollection` on, no `DesiredCapacity`, rolling update (batch 1, 15 min signal timeout) and creation policy with signals (ADR 0004), created after the listener, no instance maintenance policy, no deletion protection setting in the template | dev min 1 max 2, prod min 2 max 4 (template rule: prod min 2 or 3) | on-demand hours |
| Scaling policies (2) | `AWS::AutoScaling::ScalingPolicy` | - (no name property) | Target tracking: requests per target (1,000/min) and average CPU at the type baseline; no predictive scaling | CPU target dev 10 %, prod 20 % | 4 managed alarms |
| Lifecycle hook | `AWS::AutoScaling::LifecycleHook` | `asgh-useast2-oecalc-instance-drain-<env>` (acronym `asgh` to add) | 90 s drain of the worker on termination, completed by the worker, default result `CONTINUE` | same | free |
| Load balancer | `AWS::ElasticLoadBalancingV2::LoadBalancer` | `alb-useast2-oecalc-instance-<env>` | Internet-facing, IPv4, 2 public subnets, drop invalid headers, desync `defensive`, idle timeout 60 s, access logs on (prefix `alb`) to the bucket below | prod deletion protection; access logs in both environments | hourly + LCU + 2 public IPv4 |
| Target group | `AWS::ElasticLoadBalancingV2::TargetGroup` | `tg-useast2-oecalc-instance-<env>` | HTTPS 8443 to instances, health `GET /api/instance/v1/health` over HTTPS every 10 s, timeout 5 s, 2/2 thresholds, code 200, deregistration delay 30 s | same | free |
| HTTPS listener | `AWS::ElasticLoadBalancingV2::Listener` | - | 443, `ELBSecurityPolicy-TLS13-1-2-2021-06`, certificate from the deploy-time parameter `CertificateArn` (the workflow reads `/oecalc/<env>/api-certificate-arn`), forward to the target group; no port 80 listener | same | free |
| Web ACL association | `AWS::WAFv2::WebACLAssociation` | - | Only when the optional `WebAclArn` parameter is set; empty in spec 001 (DEV-02, IB-03) | none in spec 001 | n/a |
| Access logs bucket | `AWS::S3::Bucket` + policy | `bckt-useast2-oecalc-instance-alblogs-<account-id>-<env>` | ALB access logs: SSE-S3 (only option for ALB log delivery), versioning with noncurrent versions expired after 1 day, block public access, `BucketOwnerEnforced`, TLS-only, only `logdelivery.elasticloadbalancing.amazonaws.com` may write under `alb/AWSLogs/<account>/` (plus the regional ELB account when the optional `ElbLogDeliveryAccountId` parameter is set; empty in both parameter files) | lifecycle 14 / 90 days; prod: server access logging to the bucket below (S3-14); dev: none (non-prod setting) | cents |
| Server access logs bucket | `AWS::S3::Bucket` + policy | `bckt-useast2-oecalc-instance-s3logs-<account-id>-prod` (53 characters) | Server access logs of the ALB logs bucket (S3-14), prefix `alblogs/`: SSE-S3 (only option for server access log delivery), versioning with noncurrent versions expired after 1 day, block public access, `BucketOwnerEnforced`, TLS-only, only `logging.s3.amazonaws.com` may write (`aws:SourceArn` = the ALB logs bucket, `aws:SourceAccount`); no access logging of itself | prod only, lifecycle 90 days | cents |
| Published parameters (2) | `AWS::SSM::Parameter` | `/oecalc/<env>/api-backends/instance/dns-name`, `/oecalc/<env>/api-backends/instance/hosted-zone-id` | Alias target for shared-resources (standard tier, plain strings) | same | free |
| Alarms (16 per environment) | `AWS::CloudWatch::Alarm` | `alrm-useast2-oecalc-instance-<check>-<env>`, both: `unhealthy-hosts`, `healthy-below-min`, `target-5xx`, `elb-5xx`, `history-dlq`, `events-dlq`, `queue-age`, `worker-failed`, `worker-heartbeat` (missing = breaching), `notifier-failed`, `table-throttle`, `at-max`, `logs-silent` (api `IncomingLogEvents` < 1 in 2 x 5 min, missing = breaching), `credits-low` (`CPUCreditBalance`); prod: `nat-port-alloc` (`ErrorPortAllocation` > 0), `nat-packets-drop` (`PacketsDropCount` > 0, 2 of 3); dev: `natswitch-errors` (Lambda `Errors` >= 1, also raised by the 08:15 check), `natswitch-dlq` | Requirements 7.10 and 9.5; action and OK action to the alerts topic | as listed | USD 0.10 each |
| Night mute rule | `AWS::CloudWatch::AlarmMuteRule` | `almr-useast2-oecalc-instance-night-dev` (acronym `almr` to add) | `cron(0 22 * * *)`, duration `PT10H20M`, time zone `America/Panama`; mutes `logs-silent`, `worker-heartbeat`, `worker-failed`, `notifier-failed`, `target-5xx`; never `unhealthy-hosts`, `healthy-below-min`, `elb-5xx` or the switch alarms; tags and cron dialect to prove (design review 8, P2) | dev only | not verified (expected free) |
| Event rules on the default bus (2) | `AWS::Events::Rule` | `evr-useast2-oecalc-instance-launch-failed-<env>`, `evr-useast2-oecalc-instance-deploy-failed-<env>` | Filtered: `aws.autoscaling` launch/terminate unsuccessful with `detail.AutoScalingGroupName` = this group; `aws.cloudformation` status change `UPDATE_ROLLBACK_*`/`ROLLBACK_*` with `resources` prefixed by the ARN of this app stack plus `/` (rollbacks of the network and data stacks are not covered); to the alerts topic (imported), DLQ the events DLQ (imported name), retry 185 attempts or 24 h | same | free |

### Read from other repositories (never created here)

| Item | Owner | Use |
|---|---|---|
| `/oecalc/<env>/api-certificate-arn` | shared-resources | Listener certificate; deployment fails before any change when missing |
| SAM artifacts bucket (name in the GitHub environment variable `ARTIFACTS_BUCKET_NAME`, not read from SSM) | accounts baseline | SAM packaging and the application bundle; the workflow fails early when the variable is empty; IB-05 later publishes it as a parameter |
| `iamp-useast2-baseline-boundary-<env>` | accounts baseline | Permissions boundary of every role of this repository |
| `SSM-SessionManagerRunShell` preferences document and its CloudWatch Logs destination | accounts baseline | Session transcripts (requirement 10.2); the deploy check requires it and passes the log group as `SessionLogGroupName` |
| Cognito user pool | webpage | Issuer and keys of the ID token (`COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`) |
| Regional web ACL | baseline, backlog IB-03 | Not used in spec 001 (DEV-02) |
| DNS Firewall rule group | account add-ons, backlog IB-04 | Not associated in spec 001 (DEV-08) |

### External dependencies (before the first deployment)

| Dependency | Repository or owner | Blocks |
|---|---|---|
| Register `10.51.0.0/16` (dev) and `10.52.0.0/16` (prod) in `docs/ip-plan.md` with `/24` in use; read prod VPC ranges first (not read yet) | accounts baseline | network stack |
| Session Manager preferences document in dev and prod, with the name of its log group | accounts baseline | deploy check, instance role |
| Deploy role: OIDC trust limited to this repository and environment, SSM read scope, `lambda:InvokeFunction` on the dev switch, alarm mute rule and Scheduler rights with `iam:PassRole` of the scheduler role, `s3:PutObject` on the artifacts prefix (S-09); stack actions on the three stacks `stk-useast2-oecalc-instance-{network,data,app}-<env>` (with ADR 0008: `stk-useast2-oecalc-instance-<env>` and `stk-useast2-oecalc-instance-<env>-*`), and `s3:GetObject`/`PutObject` on `<repo>/sam/<env>/*`, `cloudformation:TagResource`/`UntagResource`/`GetTemplateSummary`/`ValidateTemplate`/`GetStackPolicy`, `s3:ListBucket` with an `s3:prefix` condition and `s3:GetBucketLocation` (design review 3.11, ADR 0008; exact list from P11); boundary allows the switch role actions (design review 8, P1) | accounts baseline | deploy workflows |
| Certificate parameter `/oecalc/<env>/api-certificate-arn` (exists in dev) and registration of the `instance` backend and its weights | shared-resources | listener, DNS |
| Acronyms `asgh` (lifecycle hook) and `almr` (alarm mute rule) in the team naming table | team standards | naming checks |
| GitHub environments dev and prod: secrets `ROLE_ARN`, `AWS_ACCOUNT_ID`, `SUPPORT_EMAIL`; variables `COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`, `ALLOWED_ORIGIN`, `ARTIFACTS_BUCKET_NAME` | owner (stage 9) | deploy workflows |

### Cost drivers for the estimate (`us-east-2`, on-demand)

| Driver | Dev | Prod | Hours or volume |
|---|---|---|---|
| Application Load Balancer (hours + LCU, about 0.1 LCU) | 1 | 1 | 730 h |
| Public IPv4 addresses of the load balancer | 2 | 2 | 730 h each |
| NAT gateway, zonal | 1, on 08:00-22:00 (14 h x 30.4 days = about 426 h) | 1 | prod 730 h |
| Elastic IP of the NAT gateway (billed as public IPv4, attached or idle) | 1 | 1 | 730 h |
| NAT data processing (logs, metrics, events, SQS polling, SSM, JWKS; S3 and DynamoDB go through gateway endpoints) | about 2 GB | about 5 GB | per GB (estimate) |
| Cross-AZ transfer from AZ b to the NAT gateway | none or negligible | about 1-2 GB | per GB |
| EC2 instances, Linux arm64, standard credit mode | 1 x `t4g.micro` (scale to 2) | 2 x `t4g.small` (scale to 4; a full month at 4 is about USD 124, above the 115 cap; the `at-max` alarm mails first) | 730 h |
| EBS `gp3` root volumes | 1 x 8 GiB | 2 x 8 GiB | month |
| KMS customer managed key | 1 | 1 | month |
| CloudWatch alarms (16 own + 4 target tracking) | 20 | 20 | month |
| CloudWatch Logs (3 groups; dev + switch log; prod + flow logs) | 14 days | 90 days | ingestion per GB |
| ALB access logs bucket | 14 days | 90 days | storage, cents |
| Server access logs bucket (S3-14) | none | 1, 90 days (a few thousand small log objects per month, MB) | storage, cents |
| X-Ray traces (OTel SDK, CloudWatch agent OTLP) | none | about 5 % of requests (about 50,000 traces at 1M requests) | per trace |
| DynamoDB on-demand, SQS, EventBridge, SNS | per request | per request + PITR + Contributor Insights + 35-day backups | usage |
| Dev NAT switch: Lambda (arm64, 128 MB, about 3 runs/day plus deploys, up to 5 min each), 3 schedules (about 91 runs/month), DLQ, mute rule | cents | none | usage |
| Not billed here | regional web ACL (none in spec 001), certificate (free), DNS (shared-resources) | | |

Instance surplus credits: none (standard credit mode). Dev window: the NAT gateway is off 22:00-08:00 America/Panama every day
(10 h); a deployment outside the window turns it on until the next 22:00.

ADR 0008 (root stack, planned) would add no billed resource: nested stacks are free and the packaged templates are a few hundred KB in the
artifacts bucket.

Prod cap: USD 115 covers typical use (2 instances, about 98 in the FinOps estimate of revision 2); a full month at the maximum
of 4 instances is about 124. Revision 3 adds only cents (prod server access logs bucket, third schedule).
