# ADR 0007: One managed NAT gateway per environment, removed at night in dev

Status: Accepted (owner approval 2026-11-13). Proposed (2026-11-12, stage 5 design of spec 001; supersedes ADR 0002). Revised 2026-11-13: switch contract, ordering and
08:15 check after the design re-check; owner decisions DEV-07 (single prod NAT gateway) and DEV-08 (egress on 443).

## Context

Instances have no public IPv4 address and live in private subnets (constitution, no exceptions; the NAT instance was rejected).
They call EventBridge, SQS, CloudWatch Logs and metrics, Systems Manager, CloudFormation (signals), Elastic Load Balancing
(target health before the signal), Auto Scaling (lifecycle completion), X-Ray (prod) and the Cognito key set, plus S3 and
DynamoDB. The IPv6 egress-only path (ADR 0002) was dropped: `ssm` and `cloudformation` standard hosts have no AAAA record and
the agents need opt-in dual-stack settings. Interface endpoints for every service cost more than a NAT gateway. Cost caps:
dev USD 80, prod USD 115 per month. The owner accepts a dev outage at night (DEV-06) to save about USD 15 per month.

## Decision

- One zonal NAT gateway per environment in public subnet `a`, with an Elastic IP. One private route table for both private
  subnets: `0.0.0.0/0` to the NAT gateway, S3 and DynamoDB prefix lists to the gateway endpoints. No IPv6 in the VPC.
- The S3 and DynamoDB gateway endpoints stay (free): bundle, Amazon Linux packages and table traffic avoid NAT data processing,
  DynamoDB never crosses the internet (team rule), and instances can boot and read history while the dev NAT gateway is off.
  The instance role statements for S3 and DynamoDB carry `aws:SourceVpce`.
- Prod: the NAT gateway and its route are resources of the network stack, always on. One gateway only (DEV-07): a second one in
  AZ `b` adds USD 36.50 per month and takes prod to about 134, above the cap.
- Outbound traffic from the instances is HTTPS through the NAT gateway; further domain filtering is backlog IB-04.
- Dev: the NAT gateway and its default route are owned by the function `fnc-useast2-oecalc-instance-natswitch-dev` (network
  stack, Python 3.14, arm64, outside the VPC, timeout 840 s, no reserved concurrency). The Elastic IP stays in the stack.
  EventBridge Scheduler (time zone `America/Panama`) invokes it asynchronously, retry 2, DLQ:
  - `on` at 08:00: find the gateway by `Name` tag AND state `pending`/`available`; create it if absent (stack Elastic IP, `Name`
    and the five mandatory tags), wait until `available`; `CreateRoute`, or `ReplaceRoute` when a route (also a blackhole) exists.
  - `check` at 08:15: if the gateway is not `available` or the route is not `active`, run `on`, then fail with an error so the
    unmuted `natswitch-errors` alarm mails. This covers a failed or missed 08:00 run, which the night mute would otherwise hide.
  - `off` at 22:00: delete the route if present, delete the gateway if present, wait; success when nothing exists. It skips
    (and logs) while the network or app stack is in any `*_IN_PROGRESS` state, so a deployment that crosses 22:00 is not broken;
    the gateway then stays on until the next 22:00 (about USD 0.50).
  - `on` and `check` refuse while the network stack is `DELETE_IN_PROGRESS`.
  Every action is idempotent, so duplicate or concurrent invocations converge (owner preference: no reserved concurrency).
- Custom resource of the network stack backed by the same function: create = `on` (first deployment at any hour), delete = `off`
  and wait, update = no-op returning the same constant physical id (a property change never runs `off`). `ServiceTimeout` 900 s;
  the response is always sent from a `finally` block (standard library, no new dependency), `FAILED` with a reason when less than
  30 s of the function timeout remain.
- Delete order: the three schedules `DependsOn` the custom resource (they go first); the custom resource `DependsOn` both public
  subnets, the Elastic IP, the private route table, the internet gateway attachment and the gateway endpoints (they go after it).
- The dev deploy workflow invokes `on` before deploying the app stack: synchronous invoke with `--cli-read-timeout 900`,
  `--cli-connect-timeout 60` and `AWS_MAX_ATTEMPTS=1` (no CLI retry).
- Switch role: create with `aws:RequestTag/Name`, `repo-name`, `project-name` and `env-type` equal to this repository's values;
  tagging only with `ec2:CreateAction = CreateNatGateway`; delete with the same values as `aws:ResourceTag` conditions;
  `CreateRoute`, `ReplaceRoute`, `DeleteRoute` on the private route table only; `DescribeNatGateways`, `DescribeRouteTables`,
  `DescribeSubnets`, `DescribeAddresses` on `*`; `cloudformation:DescribeStacks` on the network and app stacks; baseline
  permissions boundary. Dependent actions of `CreateNatGateway` with an existing allocation and the boundary are proven by
  `iam simulate-principal-policy` and `check_exec_role.py` before the IaC is merged (design review, section 8, P1).
- Dev alarms that depend on the outbound path are muted by `AWS::CloudWatch::AlarmMuteRule` from 22:00 to 08:20: `logs-silent`,
  `worker-heartbeat`, `worker-failed`, `notifier-failed`, `target-5xx`. Never muted: `unhealthy-hosts`, `healthy-below-min`,
  `elb-5xx` and the switch alarms. `ActionsEnabled` stays true.

## Consequences

- Prod, AZ `a` lost (runbook): instances in AZ `b` stay healthy for the ALB (the health check does not test the outbound path),
  so the ALB keeps routing to them; history reads and health answer, every calculation returns 500, logs wait on disk, Session
  Manager and deployments stop. `target-5xx` and `logs-silent` mail. Recovery is automatic when AZ `a` returns; an optional,
  owner-authorized manual step creates a temporary NAT gateway in public subnet `b` and points the private route at it, then
  removes it and redeploys the network stack to clear the drift. Traffic from AZ `b` crosses AZs (cents).
- Dev from 22:00 to 08:20: calculations return 500, internal-error notifications are lost, logs wait on disk, Session Manager
  and deployments are unavailable (design review, section 3.8). A schedule disabled by hand sends no mail (CloudTrail only).
- Cost drivers: NAT gateway hours (prod 730, dev about 426) and data processing, one Elastic IP per environment; the switch
  function, three schedules and the mute rule cost cents.
- To prove in dev (design review, section 8): role simulation (P1), mute rule (P2), one night destroy and create (P3), a deploy
  crossing 22:00 (P4), the 08:15 check with the gateway off (P8).

## Amendment (2026-12-22)

As built (spec 004, [ADR 0009](0009-two-root-stacks.md); deployed to `dev` on
2026-12-22, `prod` never): the switch belongs to the nested `NetworkStack` of
the foundation root and deployments run foundation first, then app. The deploy script, not a CLI call in the workflow, invokes
`on` synchronously: in dev before the foundation change set when the foundation exists, and again before the app change set.
The script calls the switch with the standard client retries (up to 5 retries after the first attempt, only on lost
connections or timeouts, throttling or service errors; the actions are idempotent). This replaces the "no retry" of the decision.

## Amendment (2026-12-22, stack layout)

As built, where this ADR says the network stack is redeployed, the network is now the nested `NetworkStack` of the foundation
root, see [ADR 0009](0009-two-root-stacks.md).
