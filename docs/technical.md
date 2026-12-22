# Technical documentation

**Not deployed yet.** The code, templates and workflows exist and are checked offline; no behaviour in AWS is proven.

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

Settings read by the services (a missing or invalid one stops the process): `ENVIRONMENT`, `BACKEND_NAME`, `ALLOWED_ORIGIN`,
`COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`, `LOG_LEVEL`, `AWS_REGION`, `HISTORY_TABLE_NAME`, `HISTORY_INDEX_NAME`,
`EVENT_BUS_NAME`, `HEARTBEAT_FILE`, `TLS_CERTIFICATE_FILE`, `TLS_KEY_FILE` (API), `HISTORY_QUEUE_URL`,
`AUTOSCALING_GROUP_NAME`, `LIFECYCLE_HOOK_NAME` (worker), `OTEL_SDK_DISABLED`, `OTEL_TRACES_SAMPLER_ARG` (traces, prod only).

Logs are JSON lines with an allow-list of fields; tokens and headers are not written. Request bodies and queries are written,
cut at 2000 characters. Traces go from the API to the CloudWatch agent (prod, 5 % sample).

## Local checks

`bash scripts/ci_local.sh [job ...]` runs the same commands as the CI. Jobs: `governance`, `actionlint`, `docs`, `python`,
`cloudformation`, `scripts`; no argument runs all. It needs the Python version in `scripts/ci/versions.env`, git, curl, jq
and network for pinned downloads; shellcheck is optional. It uses no AWS credentials.

## Configuration of GitHub

Names only; values are never stored in the repository.

| Scope | Secrets | Variables |
|---|---|---|
| Environments `dev`, `prod` | `ROLE_ARN`, `AWS_ACCOUNT_ID`, `SUPPORT_EMAIL` | `AWS_REGION` (`us-east-2`), `COGNITO_USER_POOL_ID`, `COGNITO_APP_CLIENT_ID`, `ALLOWED_ORIGIN`, `API_HOST_NAME`; `IAC_TOOL` unset or `cloudformation`; `prod`: `PROD_NESTED_POLICY_REHEARSAL` |
| Repository | `CHECKOV_RULES_READ_TOKEN`, `SNYK_TOKEN` (optional) | `DEPLOY_ON_PUSH`, `RUN_CI_ON_GITHUB`, `SKIP_SNYK` |

Non-secret values per environment are in `aws/cloudformation/parameters/<env>-us-east-2.json`.

## Workflows

| Workflow | Trigger | Purpose |
|---|---|---|
| `ci.yml`, `aws-ci.yml` | pull requests; called by the deploy workflows (`aws-ci.yml` also on pushes) | Jobs of `ci_local.sh` |
| `custom-rules-scan.yml` | pushes and pull requests to `develop` and `main` | Organization custom Checkov rules at a pinned commit |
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
`aws/scripts/guard_allowlist.json` (empty) and any change of a VPC, subnet or security group that would replace it.

The smoke test connects to the load balancer with the `API_HOST_NAME` name (certificate validation on) and requires health
`200` and `401 UNAUTHORIZED` for an `add` without token on both prefixes.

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
6. To publish the DNS alias, deploy shared-resources (weight 0 until the owner raises it).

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

1. Confirm that the weight of this backend (`API_WEIGHT_INSTANCE`) is 0 in shared-resources and applied there. The workflow
   does not check it.
2. `gh workflow run destroy-dev.yml --ref develop -f mode=plan` and read the list.
3. `gh workflow run destroy-dev.yml --ref develop -f mode=destroy -f confirm=over-engineered-simple-calculator-instance-version`.
   It turns the NAT off, empties the access log bucket, deletes the app root, then the foundation root, and lists leftovers by tag.
4. If the load balancer delivered a late log object after the bucket was emptied, the bucket deletion fails: run `destroy` again.
5. The dev KMS key remains pending deletion for 7 days.

Prod has no destroy workflow. The table and the load balancer have deletion protection and the key and vault are retained.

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

- Nothing is proven in a running environment: the NAT switch, the mute rule, the rolling update and its rollback, the
  stack policies and the CPU credit alarm query (tag filters) still need a dev deployment.
- One NAT gateway per environment; if AZ a fails in prod, calculations fail until it returns. A temporary manual gateway in the
  other zone is an owner-authorized option ([ADR 0007](adr/0007-nat-gateway-outbound-path-and-dev-night-schedule.md)).
- The rollback e-mail rule watches the app root; for the foundation root, read the workflow result.
- The change set guard refuses any removal, so removing a resource needs a planned change to the allow-list or a manual step.
- One region; no disaster recovery region.
