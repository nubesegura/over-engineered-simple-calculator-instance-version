# Technical documentation

`dev` was deployed from these templates and tested end to end on 2026-12-22; `prod` has never been deployed. What that did not
exercise is listed under [Known limits](#known-limits).

## Code layout

| Path | Contents |
|---|---|
| `core/calculator_core/` | Cloud-agnostic core: `domain`, `application` (use cases, ports), `adapters` (HTTP, queue, in-memory), `config`. Import contracts in `.importlinter` |
| `aws/src/calculator_aws/` | AWS adapters, composition root, entry points `api` (Uvicorn, HTTPS 8443) and `worker` |
| `aws/src/natswitch/` | Dev NAT switch function |
| `aws/instance/` | `user-data.sh`, `bootstrap.sh`, systemd units `calc-api` and `calc-worker`, CloudWatch agent files, logrotate |
| `aws/cloudformation/` | Root and nested templates, registry `templates/stacks.json`, parameter files, `samconfig.toml` (build, validate, package) |
| `aws/scripts/` | Bundle build and upload, packaging, change sets and guard, front checks, smoke test, destroy, leftover check |
| `scripts/` | `ci_local.sh`, tool versions, diagram and animation builders |
| `azure/` | Reserved for a later replica (not in the repository yet) |

Python 3.14 on arm64. The API is FastAPI on Uvicorn. Architecture and inventory: [architecture.md](architecture.md).

## Instance runtime

The bundle (`<repo>/<env>/<commit>.tar.gz`, standalone CPython for aarch64, pinned wheels, code, instance assets) is built on
an x86 runner and downloaded by the instance, which refuses a different SHA-256
([ADR 0004](adr/0004-s3-bundle-and-cloudformation-rolling-update.md)). The bootstrap installs the CloudWatch agent, creates a
one-day self-signed certificate on a tmpfs, writes `/etc/calc/calc.env`, starts both services and signals CloudFormation only
after the load balancer reports the target healthy. No secret is in user data or in the environment file.

Settings read by the services (an invalid setting, or a missing one without a default, stops the process): `ENVIRONMENT`, `BACKEND_NAME`, `ALLOWED_ORIGIN`,
`COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`, `LOG_LEVEL`, `AWS_REGION`, `HISTORY_TABLE_NAME`, `HISTORY_INDEX_NAME`,
`EVENT_BUS_NAME`, `HEARTBEAT_FILE`, `TLS_CERTIFICATE_FILE`, `TLS_KEY_FILE` (API), `HISTORY_QUEUE_URL`,
`AUTOSCALING_GROUP_NAME`, `LIFECYCLE_HOOK_NAME` (worker), `OTEL_SDK_DISABLED`, `OTEL_TRACES_SAMPLER_ARG` (traces, prod only).

Logs are JSON lines with an allow-list of fields; tokens and headers are not written. Request bodies and queries are written,
cut at 2000 characters. The `Response sent` line carries the method, the path and the status. A logged exception is written as its
types and frames, never its text. Traces go from the API to the CloudWatch agent (prod, 5 % sample).

## Local checks

`bash scripts/ci_local.sh [job ...]` runs the same commands as the CI. Jobs: `governance`, `actionlint`, `docs`, `python`,
`cloudformation`, `terraform`, `scripts`; no argument runs all. It needs the Python version in `scripts/ci/versions.env`, git, curl, jq
and network for pinned downloads; `terraform` also needs Terraform and Terragrunt; shellcheck is optional. It uses no AWS credentials.

## Configuration of GitHub

Names only; values are never stored in the repository.

| Scope | Secrets | Variables |
|---|---|---|
| Environments `dev`, `prod` | `ROLE_ARN`, `AWS_ACCOUNT_ID`, `SUPPORT_EMAIL` | `AWS_REGION` (`us-east-2`), `COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`, `ALLOWED_ORIGIN`, `API_HOST_NAME`; `IAC_TOOL` unset or `cloudformation` (`dev` only: also `terraform`); `prod`: `PROD_NESTED_POLICY_REHEARSAL` |
| Repository | `CHECKOV_RULES_READ_TOKEN`, `SNYK_TOKEN` (optional) | `DEPLOY_ON_PUSH`, `RUN_CI_ON_GITHUB`, `SKIP_SNYK` |

Non-secret values per environment are in `aws/cloudformation/parameters/<env>-us-east-2.json`.

## Workflows

| Workflow | Trigger | Purpose |
|---|---|---|
| `ci.yml`, `aws-ci.yml` | `ci.yml`: pull requests and called by the deploy workflows; `aws-ci.yml`: only called by `ci.yml` | Jobs of `ci_local.sh` |
| `custom-rules-scan.yml` | pushes and pull requests to `develop` and `main` | Organization custom Checkov rules, always the newest version (`main`) |
| `security-scan.yml` | pushes, pull requests, weekly, manual | pip-audit, Snyk when enabled, gitleaks, Dependabot coverage, drift of generated files |
| `deploy-dev.yml` | manual (`deploy`, `review-only`, `evidence`), or push to `develop` when `DEPLOY_ON_PUSH` is `true` | `ci`, then `deploy.yml` |
| `deploy-prod.yml` | manual, or push to `main` when `DEPLOY_ON_PUSH` is `true` | `ci`, then `deploy.yml` (mode `deploy` only) |
| `deploy.yml` | called | Build, front checks, deploy, smoke test |
| `destroy-dev.yml` | manual, from `develop` | Plan or destroy dev; there is none for prod |

See the [pipelines animation](workflows-flow-animation.html).

## Deploy modes and order

| Mode | What it does |
|---|---|
| `deploy` | Full deploy, smoke test and (dev) rehearsal of the prod nested stack policies |
| `review-only` | Creates the change sets, prints the changes, deletes them. It still uploads the packaged templates to the artifacts bucket and, on a first deploy, creates and removes an empty stack. No bundle upload, NAT step or smoke test |
| `evidence` (dev) | `review-only` plus one count line per root |

On a first deploy, `review-only` shows only the foundation change set: the app change set needs foundation outputs.

Order of `cfn_deploy.py deploy` (after `sam build` of both roots and the front checks):

1. Refuse a dev start between 21:50 and 22:10 (America/Panama) and a prod start without the recorded policy rehearsal.
2. Build and upload the bundle.
3. Dev, if the foundation exists: switch the NAT on.
4. Foundation change set with nested stacks, guard, integrity check, execute (skipped if empty).
5. Prod: set the stack policies and read them back.
6. Read the foundation outputs; remove every rule of the VPC default security group and tag it; dev: switch the NAT on.
7. App change set with those outputs, guard, execute.

Stack status decides the action: missing means create; a completed status means update; `ROLLBACK_COMPLETE` means delete and
create again; `*_IN_PROGRESS` and `*_FAILED` stop the run. The guard refuses any removal, any replacement not in
`aws/scripts/guard_allowlist.json` and any change of a VPC, subnet or security group that would replace it. The
list allows no certain replacement. It accepts two conditional ones, when the named property is the only possible cause:
the NAT switch custom resource (`ServiceToken`) and the Auto Scaling group (`LaunchTemplate`). When the group is accepted,
its two scaling policies and its drain hook also pass if their only possible cause is the reference to the group
(`AutoScalingGroupName`).

The smoke test connects to the load balancer with the `API_HOST_NAME` name (certificate validation on) and requires health
`200` and `401 UNAUTHORIZED` for an `add` without token on both prefixes.

## Terraform path (dev)

With the variable `IAC_TOOL=terraform`, Deploy DEV and Destroy DEV use the units of `aws/terraform` instead of the two
CloudFormation roots, which must not exist. Deploy modes are `deploy` and `review-only` (plans and checks, applies nothing).
Order: network, data, nat-scheduler, NAT on, edge, compute, instance refresh, alarms, smoke test. Destroy DEV turns the NAT
off and then destroys alarms, compute, edge, nat-scheduler, data and network with saved destroy plans.

- **An instance refresh is active** (the run stops before compute or before a destroy):
  `aws autoscaling describe-instance-refreshes --auto-scaling-group-name asg-useast2-oecalc-instance-dev`, then
  `aws autoscaling rollback-instance-refresh --auto-scaling-group-name asg-useast2-oecalc-instance-dev`, wait for
  `RollbackSuccessful` and run again.
- **NAT schedules:** on, as in the CloudFormation version. During a first creation the run keeps them off until the servers
  exist and turns the gateway off if it fails. Destroy DEV refuses from 07:30 to 08:20 (America/Panama).
- **State lock left by a canceled or timed-out job:** the next run says the state is locked. After checking that no run is
  active, the owner runs `terragrunt force-unlock <lock-id>` in that unit folder.
- **The first creation of the group fails:** the group stays tainted, so the next plan replaces it and the plan check stops
  the run. Fix the cause, then the owner destroys the `compute` unit and runs the deployment again.

## Dev NAT schedule

| Time (America/Panama) | Action |
|---|---|
| 08:00 | `on`: create the gateway and the private default route |
| 08:15 | `check`: restore and fail on purpose (alarm mail) if the path is down |
| 22:00 | `off`: delete them; skipped while a stack operation is in progress |
| 22:00 to 08:20 | The five outbound-dependent alarms are muted |

A deploy outside the window turns the path on until the next 22:00 ([ADR 0007](adr/0007-nat-gateway-outbound-path-and-dev-night-schedule.md)).

## Runbook

Replace `<...>` placeholders. Every command that changes AWS needs the owner's authorization.

### First dev deployment

Prerequisites: baseline and add-ons ready in the account, certificate parameter present, GitHub `dev` secrets and variables set
with real values, repository variable `DEPLOY_ON_PUSH` not `true` until the first review is done, code on `develop`.

1. Outside 21:50-22:10 (America/Panama), review without executing: `gh workflow run deploy-dev.yml --ref develop -f mode=review-only`.
2. Read the change set in the job output.
3. Deploy, outside the same window: `gh workflow run deploy-dev.yml --ref develop -f mode=deploy`.
4. Confirm the SNS subscription from the e-mail; alarms are not delivered before that.
5. Check the smoke test, the instance signal and the alarms.
6. To publish the DNS alias: deploy shared-resources (it publishes the DNS contract, weight 0 until the owner raises it), then
   add the weighted record to the records file of this project in the DNS repository (pull request, merge to plan, apply).
   shared-resources does not create the record by itself.

### First prod foundation creation rolls back

The KMS key (`KeyProd`) and the backup vault (`BackupVault`) have `DeletionPolicy: Retain`. It is **not proven** whether they
survive a rollback of a creation. Look for leftovers **before** running again: the next deploy deletes a `ROLLBACK_COMPLETE`
stack and creates it again, its reserved-name check looks only at the key alias and the SSM parameters, and a vault with the
same name would make the creation fail. The `HistoryTable` has deletion protection in prod, so a rollback may also stop in a
`*_FAILED` status (not proven); then read the stack events and do not delete anything blindly.

Read-only search:

```bash
aws resourcegroupstaggingapi get-resources --region us-east-2 --profile <prod-profile> \
  --tag-filters Key=repo-name,Values=over-engineered-simple-calculator-instance-version Key=env-type,Values=prod
aws backup describe-backup-vault --backup-vault-name bkv-useast2-oecalc-instance-prod --region us-east-2 --profile <prod-profile>
aws kms describe-key --key-id <key-id> --region us-east-2 --profile <prod-profile>
```

Only if a leftover is confirmed to belong to the failed creation and holds nothing: delete the empty vault
(`aws backup delete-backup-vault --backup-vault-name bkv-useast2-oecalc-instance-prod ...`) and schedule the key for deletion
(`aws kms schedule-key-deletion --key-id <key-id> --pending-window-in-days 30 ...`). Both need authorization.

### Long runs and credentials

The workflows assume the role for one hour; the deploy job limit is also 60 minutes (destroy: 120). A run that passes one hour
fails on expired credentials while CloudFormation keeps working. Wait for the stack to leave `*_IN_PROGRESS`, then run the
workflow again. If it was the first prod foundation creation and it rolled back, follow the section above first.

### Shell access to an instance

Start sessions with the project's Session Manager document so that they are logged to the project log group.

```bash
aws ssm start-session --target <instance-id> --document-name ssmd-useast2-oecalc-instance-session-<env> \
  --region us-east-2 --profile <profile>
```

### Destroy dev

The destroy deletes the load balancer. Traffic must have left it first; the workflow checks neither the weights nor the DNS.

1. Move the traffic in shared-resources: set `API_WEIGHT_INSTANCE` to 0 and give a healthy backend a weight above 0 (variables
   of its GitHub `dev` environment), then run its `dev` deployment. This publishes the DNS contract only; nothing changes in DNS.
2. In the DNS repository, edit `records/over-engineered-simple-calculator/dev.yaml`: apply the new weights and remove the record
   with `set_identifier: instance`. Open a pull request, merge it (plan), read the plan and run the apply workflow.
3. Wait some minutes and check that `api.<web-domain>` no longer resolves to this load balancer:

   ```bash
   aws elbv2 describe-load-balancers --names alb-useast2-oecalc-instance-dev --query 'LoadBalancers[0].DNSName' \
     --output text --region us-east-2 --profile <dev-profile>
   dig +short <load-balancer-dns-name>
   dig +short api.<web-domain>
   curl -s -o /dev/null -w '%{http_code}\n' https://api.<web-domain>/api/instance/v1/health
   ```

   The two address lists must have nothing in common and the last command must not print `200` (only this backend serves that
   path).
4. `gh workflow run destroy-dev.yml --ref develop -f mode=plan` and read the list.
5. `gh workflow run destroy-dev.yml --ref develop -f mode=destroy -f confirm=over-engineered-simple-calculator-instance-version`.
   It turns the NAT off, deletes the app root, then the foundation root, and lists leftovers by tag.
   `DEPLOY_ON_PUSH` must not be `true`: the next push to `develop` would create the environment again.
6. The load balancer access logs stay in the shared add-ons bucket (never emptied from here); its lifecycle removes them. The
   instance bundles and packaged templates also stay, in the add-ons artifacts bucket.
7. The dev KMS key remains pending deletion for 7 days.
8. Run the `dev` deployment of shared-resources again (manual run, reviewed), so that its DNS contract no longer lists `instance`.

Prod has no destroy workflow. The table and the load balancer have deletion protection and the key and vault are retained.

### Instance replacement

Not exercised. The Auto Scaling group replaces an instance that fails the load balancer health check. To replace one by hand (in
dev between 08:00 and 22:00, with a single instance the API is down until the new one is healthy):

```bash
aws autoscaling describe-auto-scaling-groups --auto-scaling-group-names asg-useast2-oecalc-instance-<env> \
  --query 'AutoScalingGroups[0].Instances[].[InstanceId,HealthStatus,LifecycleState]' --output table \
  --region us-east-2 --profile <profile>
aws autoscaling terminate-instance-in-auto-scaling-group --instance-id <instance-id> \
  --no-should-decrement-desired-capacity --region us-east-2 --profile <profile>
```

The drain hook gives the worker 90 s. The new instance downloads the bundle named in the launch template, so that object must
still exist in the artifacts bucket; if it does not, deploy again.

### Rollback

Not exercised. A failed rolling update is rolled back by CloudFormation to the previous launch template and bundle, and the app
rollback rule mails the alerts topic. To return to an earlier version after a successful deploy, revert the commit through a
pull request and deploy the branch (`develop`: `gh workflow run deploy-dev.yml --ref develop -f mode=deploy`; `main`:
`gh workflow run deploy-prod.yml --ref main`). If a root stays in `UPDATE_ROLLBACK_FAILED`, read the events, fix the cause and
resume the rollback:

```bash
aws cloudformation describe-stack-events --stack-name stk-useast2-oecalc-instance-app-<env> --region us-east-2 --profile <profile>
aws cloudformation continue-update-rollback --stack-name stk-useast2-oecalc-instance-app-<env> --region us-east-2 --profile <profile>
```

### Dead-letter redrive

Not exercised. Read the worker log and fix the cause first. History dead-letter queue (messages are kept 14 days; a calculation
that is already stored is not written twice):

```bash
aws sqs get-queue-url --queue-name sqs-useast2-oecalc-instance-history-dlq-<env> --region us-east-2 --profile <profile>
aws sqs get-queue-attributes --queue-url <dlq-url> --attribute-names QueueArn ApproximateNumberOfMessages \
  --region us-east-2 --profile <profile>
aws sqs start-message-move-task --source-arn <dlq-arn> --region us-east-2 --profile <profile>
aws sqs list-message-move-tasks --source-arn <dlq-arn> --region us-east-2 --profile <profile>
```

The events dead-letter queue has no source queue to move back to. For calculation events, replay the time window from the
archive `evba-useast2-oecalc-instance-<env>` (kept 14 days in dev, 30 in prod) to the calculations rule only:

```bash
aws events start-replay --replay-name <replay-name> --event-source-arn <archive-arn> \
  --event-start-time <utc-start> --event-end-time <utc-end> \
  --destination '{"Arn":"<event-bus-arn>","FilterArns":["<calculations-rule-arn>"]}' --region us-east-2 --profile <profile>
aws events describe-replay --replay-name <replay-name> --region us-east-2 --profile <profile>
```

### Maximum capacity reached

Not exercised. The `at-max` alarm means the group has run at its maximum (dev 2, prod 4) for 15 minutes. Read the recent scaling
activity and the load balancer request count and instance CPU to decide whether the load is expected:

```bash
aws autoscaling describe-scaling-activities --auto-scaling-group-name asg-useast2-oecalc-instance-<env> --max-items 10 \
  --region us-east-2 --profile <profile>
```

The maximum is the cost guard. If it must go up, change the capacity as below, with the owner's
approval of the cost ([cost drivers](architecture.md#cost-drivers-us-east-2-on-demand)).

### Changing capacity limits

Not exercised. Change the values in `aws/cloudformation/parameters/<env>-us-east-2.json`, merge through a pull request and
deploy. Do not change the group by hand: it creates drift.

| Parameter | Allowed values |
|---|---|
| `MinSize` | 1 to 3; prod 2 or 3 |
| `MaxSize` | 2 to 4, larger than `MinSize` |
| `InstanceType` | `t4g.micro`, `t4g.small` (replaces the instances) |
| `CpuTargetPercent` | 5 to 70 |

Values outside these ranges need the parameter limits changed in `templates/root-app.yaml` and `templates/nested/app.yaml`. The
target of 1,000 requests per instance is written in `templates/nested/app.yaml`.

## Troubleshooting

| Symptom | Likely cause and action |
|---|---|
| `owner action: ...` in front checks or packaging | A dependency of another repository is missing (boundary, certificate, artifacts parameter) |
| `names already exist` | Leftover key alias or SSM parameter from an earlier attempt; remove it or wait, nothing was changed |
| Refused between 21:50 and 22:10 | Wait until 22:10 |
| Change set guard refusal | The change removes or replaces a resource; review the template change |
| Stack in `*_FAILED` or `*_IN_PROGRESS` | The script stops; read the stack events (read-only) first |
| Instance never signals; rollback | Read `lg-useast2-oecalc-instance-system-<env>`: bundle download, SHA-256, health or target check |
| Smoke test TLS or connection error | Certificate name against `API_HOST_NAME`, or no healthy target |
| Calculations `500` in dev | Night window, or the NAT switch failed (`natswitch-errors`) |
| History not updated | `queue-age`, `history-dlq` and `worker-failed` alarms, then the worker log |

## Known limits

- Exercised in dev on 2026-12-22 (destroyed the same day): the first creation, one rolling update, the rehearsal of the nested stack policies and the
  NAT switch (`on`); the night mute rule was checked as scheduled. Not exercised: a full dev night cycle, the rollback of a
  rolling update and the delivery of an alarm e-mail. The CPU credit alarm receives data but has not been seen firing.
- In that rolling update the worker asked to complete the drain hook before it was active, so the old instance waited the
  full 90 s. The worker now retries; the retry was exercised in dev that day and the hook completed at 34 s.
- One NAT gateway per environment; if AZ a fails in prod, calculations fail until it returns. A temporary manual gateway in the
  other zone is an owner-authorized option ([ADR 0007](adr/0007-nat-gateway-outbound-path-and-dev-night-schedule.md)).
- The rollback e-mail rule watches the app root; for the foundation root, read the workflow result.
- The change set guard refuses any removal, so removing a resource needs a planned change to the allow-list or a manual step.
- One region; no disaster recovery region.
