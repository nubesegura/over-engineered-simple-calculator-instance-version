# ADR 0010: Launch hook and pipeline-started instance refresh for the Terraform path

Status: Accepted (2026-12-23, design of spec 005). For `dev` with Terraform it replaces the rollout part of
[ADR 0004](0004-s3-bundle-and-cloudformation-rolling-update.md) (signals, `CreationPolicy`, `UpdatePolicy`). ADR 0004 stays valid for
CloudFormation, and its bundle, checksum and drain decisions stay valid for both.

Two IaC tools live in this repository on purpose: CloudFormation for `dev` and `prod`, Terraform with Terragrunt as a second path for
`dev` only, selected with `IAC_TOOL`. One environment uses one tool at a time.

## Context

Terraform has no creation policy and no wait on signals. A rollout must still start the new server first, keep a bad
version out of traffic, return to the previous one within a known time and end red. Facts checked on 2026-12-23:

- Launch hooks also apply to the servers of an instance refresh, and a server registers in its target group only when the hook ends.
- Alone, an instance refresh retries for one hour before it fails.
- A refresh changes the saved configuration of the group only after it succeeds, and a rollback returns to that saved version. During
  the refresh, however, a scale-out launches the desired (new) version. Health replacements are assumed to do the same.
- The AWS provider (source of 6.75.0) first updates the group to the new launch template version and only then starts the refresh.
  Its `auto_rollback` therefore has no old version to return to
  ([provider issue 34189](https://github.com/hashicorp/terraform-provider-aws/issues/34189), open). The provider does not wait for the
  result either.

## Decision

- **Start:** launch hook of 600 s, default result `CONTINUE`. The bootstrap completes it with `CONTINUE` after the local health
  check answers 200 (limit 300 s) and with `ABANDON` on any error: that server is discarded at once, but the refresh tries again
  until the 15-minute limit. It does not wait for the target group on this path.
- **Group:** ELB health check, grace 60 s, warm-up 120 s, fixed launch template version number, resolved image id, no desired
  capacity in the code. On creation Terraform waits for the minimum number of healthy targets.
- **Ownership:** Terraform owns the launch template and ignores later changes of the version used by the group. There is no
  `instance_refresh` in the Terraform resource.
- **Replacement:** `aws/scripts/refresh_watch.py` compares the version of the group with the latest one. If they differ it starts
  a refresh with desired configuration, minimum and maximum healthy 100 % (AWS launches first and replaces one server at a time), skip
  matching and automatic rollback, and waits.
- **Return:** after 15 minutes the script calls `RollbackInstanceRefresh`; if the refresh failed alone, it follows the automatic
  rollback. In both cases it waits for the end of the return and exits with an error.
- **Limits:** it does not start with desired capacity equal to the maximum; way out: wait for the scale-in and run again, or raise the
  maximum by one with a commit. The same script, in check mode, runs before the `compute` plan and before a destroy, and stops
  if a refresh is active.
- **Scaling during a refresh:** not suspended. A script that suspends processes must also resume them, and a stopped job would leave the
  group without scaling.

## Alternatives considered

- Refresh started by the provider: less code, but the rollback returns to the same bad version.
- Refresh by the provider and a second apply with the previous bundle: all in Terraform, but the group keeps the bad version until
  that apply ends, and forever if the job is interrupted.
- CloudFormation only for the group: keeps the signals, but splits one application between two tools.
- Alarms as rollback trigger: a refresh does not start while a listed alarm is in alarm, which blocks the fix of an outage.

## Consequences

- During a refresh, scale-out and health replacements use the new version. If it is bad, the hook and the load balancer check keep it
  out of traffic, but that capacity is missing. If the only old server fails in that window, the API is down until the return.
- After a return the Terraform plan is empty although the newest template version is not in use. The pipeline summary shows both
  versions. A new deployment of the same commit tries that version again; the normal way out is a corrected commit.
- An apply without the pipeline step replaces no server.
- If the job is interrupted, the refresh goes on alone. A good version ends well; a bad one retries for up to one hour and then rolls
  back. The runbook (manual rollback, then a new run) is in `docs/architecture.md`, "Rollout".
- A failed first creation leaves the group tainted, and the plan check stops the next run: the owner destroys the `compute` unit.
- To prove in `dev`: a normal replacement, a forced failure, and a refresh close to the maximum size (behaviour not documented).
