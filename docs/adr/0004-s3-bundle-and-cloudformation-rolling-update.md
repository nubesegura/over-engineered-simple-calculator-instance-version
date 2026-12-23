# ADR 0004: Verified S3 bundle and CloudFormation rolling update without 5xx

Status: Accepted (owner approval 2026-11-13). Proposed (2026-11-12, stage 5 design of spec 001; mechanism chosen by the owner, zero-5xx details from the design review).
Revised 2026-11-13: instance maintenance policy removed, artifacts bucket name from a GitHub variable, dev deploy versus 22:00.

## Context

Amazon Linux 2023 does not provide the Python 3.14 the core needs (assumption A8), instances must be replaced rather than patched,
a broken version must roll back by itself, and a rollout must not return 5xx to clients (requirement 8.2). Dev runs one instance.
No team golden AMI pipeline exists (exception DEV-03).

## Decision

- CI builds a bundle on an arm64 runner (CPython 3.14 standalone, pinned wheels, the application) and uploads it to the account
  artifacts bucket under `over-engineered-simple-calculator-instance-version/<env>/<commit>.tar.gz`. The bucket name comes from
  the GitHub environment variable `ARTIFACTS_BUCKET_NAME` (owner decision 2026-11-13); the workflow stops before any change when
  it is empty. Backlog IB-05 later replaces it with a parameter published by a baseline add-on.
- The launch template user data carries the object key and its SHA-256; the bootstrap downloads it through the S3 gateway
  endpoint, refuses a mismatch, installs the systemd units and starts the services.
- Signal only when the ALB sees the new target healthy: after the local health check answers 200, the bootstrap polls
  `DescribeTargetHealth` for its own instance (every 10 s, at most 240 s) and runs `cfn-signal` success when the state is
  `healthy`, failure otherwise. Outside a CloudFormation update a failed signal call is ignored (night replacements in dev).
- Auto Scaling group: `HealthCheckType` ELB, `HealthCheckGracePeriod` 300 s, `DefaultInstanceWarmup` 120 s, `MetricsCollection`
  on, no `DesiredCapacity` in the template (each deployment keeps the scaled capacity), no instance maintenance policy.
  Revision 3 removed the 100-200 % policy: it governs Auto Scaling replacements, not CloudFormation rolling updates (the
  `UpdatePolicy` below drives those), and its behaviour when the group is already at its maximum was not verified. Health
  replacements of a single dev instance replace an instance that is already failing, so the default order loses nothing.
- `CreationPolicy`: `ResourceSignal` count = minimum size (dev 1, prod 2), timeout `PT15M`; `MinSuccessfulInstancesPercent` 100.
- `UpdatePolicy.AutoScalingRollingUpdate`: `MaxBatchSize` 1, `MinInstancesInService` = minimum size (1 < max 2 in dev,
  2 < max 4 in prod), `MinSuccessfulInstancesPercent` 100, `WaitOnResourceSignals` true, `PauseTime` `PT15M` (timeout per
  batch, maximum `PT1H`), `SuspendProcesses`: `HealthCheck`, `ReplaceUnhealthy`, `AZRebalance`, `AlarmNotification`,
  `ScheduledActions`.
- Termination: lifecycle hook `asgh-useast2-oecalc-instance-drain-<env>` (90 s, default `CONTINUE`); the ALB drains the target
  (30 s); the worker stops polling, finishes in-flight messages and calls `CompleteLifecycleAction` (instance role, scoped to the
  group ARN), so a termination does not wait the full 90 s. The instance metadata shows the target state `Terminated` while
  the target still drains, before the hook action is active (`Terminating:Wait`), so the worker retries every 5 s for up to
  90 s. A stop of the service without a termination neither retries nor waits. The first dev rolling update (2026-12-22) called
  once, was refused and waited the full 90 s; the retry was exercised in dev on 2026-12-22 (hook completed at 34 s).
- For the Terraform path in `dev`, [ADR 0010](0010-instance-refresh-rollout-for-terraform.md) replaces the rollout part.
- A missing or failed signal rolls the stack back to the previous launch template version; an EventBridge rule filtered on the
  app stack mails the rollback.

## Alternatives considered

`AutoScalingInstanceRefresh` update policy (keeps Auto Scaling processes running, documented by CloudFormation) and an instance
refresh started by the pipeline: not chosen, the owner chose the rolling update with signals.

## Consequences

- No AMI to build or keep; deviation from the team golden AMI control (DEV-03).
- With `MinInstancesInService` equal to the current capacity, CloudFormation launches a temporary extra instance before
  terminating an old one (documented behaviour, confirmed in stage 4 with one dev rollout).
- Rollback restores the exact previous bundle as long as its object exists. A deployment takes about 5 minutes per instance.
- Dev deployments need the outbound path: the dev workflow turns the NAT gateway on first (synchronous invoke, read timeout
  900 s, no CLI retry), and the 22:00 `off` skips while a stack operation is in progress, so a rollout that starts at 21:50 is
  not cut by the schedule (ADR 0007).
- To prove in dev before the IaC is merged: one rollout with a forced rollback (signal after `DescribeTargetHealth`, temporary
  extra instance, lifecycle completion, rollback mail) and one deploy crossing 22:00 (design review, section 8, P4).

## Amendment (2026-12-22)

As built (spec 004; deployed to `dev` on 2026-12-22, `prod` never): the artifacts bucket name is read at run time from the SSM parameter
`/addons/org/sam-artifacts/bucket-name`, which replaces the `ARTIFACTS_BUCKET_NAME` GitHub variable (backlog IB-05). The bundle
is built on an x86 runner with aarch64 wheels, not on an arm64 runner. Packaged nested templates and the switch function go
under `over-engineered-simple-calculator-instance-version/sam/<env>/`, outside the `<env>/` prefix the instances read.
