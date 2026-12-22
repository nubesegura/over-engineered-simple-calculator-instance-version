# ADR 0003: Graviton burstable instances, Amazon Linux 2023 and target tracking

Status: Accepted (owner approval 2026-11-13). Proposed (2026-11-12, stage 5 design of spec 001; sizes and credit mode chosen by the owner)

## Context

Capacity is fixed by the owner: dev 1-2 instances always on, prod 2-4 across 2 AZs, alarm at maximum. The load is small and has no
daily pattern. The API and the history worker share each instance.

## Decision

- Launch template with Amazon Linux 2023 arm64 resolved at deploy time from `/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64`.
- `t4g.micro` in dev and `t4g.small` in prod (standard credit mode: no surplus-credit charges; under sustained load the CPU is held at the baseline), root `gp3` 8 GiB encrypted.
- Two target tracking policies: ALB requests per target (1,000 per minute) and average CPU at the per-vCPU baseline of the
  type (dev 10 %, prod 20 %; documented t4g baselines, not read from an API), so the group scales out before credits run down;
  a target above the baseline would drain the credits and then report a throttled, lower CPU. Alarm `credits-low` on
  `CPUCreditBalance`. Default instance warmup 120 s;
  ELB health checks; no instance maintenance policy (removed 2026-11-13, see ADR 0004). No predictive scaling, no scheduled actions, no Spot.
- The history worker runs on the API instances as its own systemd service.

## Consequences

- About USD 6 (dev) and USD 25 (prod) per month of instance cost.
- Targets are initial values; the stage 5 load test confirms or changes them.
- A new AMI arrives only with a deployment (patching by replacement).
