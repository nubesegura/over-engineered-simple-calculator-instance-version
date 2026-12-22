# ADR 0006: Own VPC and the `instance` descriptor in every resource name

Status: Accepted (owner approval 2026-11-13). Proposed (2026-11-12, stage 5 design of spec 001)

## Context

The `sls` backend uses names without a descriptor (`tb-useast2-oecalc-history-<env>`, `evb-useast2-oecalc-<env>`,
`alias/kms-useast2-oecalc-<env>`, `sqs-useast2-oecalc-history-<env>`) in the same accounts and region, so the example name of the
constitution would collide. The network must be its own stack with a range from the IP plan of the accounts baseline.

## Decision

- Every name carries `instance` after the context: `<acronym>-useast2-oecalc-instance[-<descriptor>]-<env>`.
- Three stacks: `stk-useast2-oecalc-instance-network-<env>`, `...-data-<env>`, `...-app-<env>`.
- Own VPC per environment, IPv4 only: dev `10.51.0.0/24`, prod `10.52.0.0/24` (blocks `10.51.0.0/16` and `10.52.0.0/16`
  reserved, taken from the free `10.51`-`10.59` block of the IP plan; dev account read 2026-11-12: only `172.31.0.0/16` and
  `10.22.0.0/24` in use in us-east-2; prod not read), two AZs,
  two public `/26` subnets for the load balancer and two private `/26` subnets for instances. The ranges are registered in
  `docs/ip-plan.md` of the accounts baseline in the same change window (that repository's work).

## Consequences

- No collision with `sls`; the history data of the two backends stay in separate tables with the same layout.
- New acronyms to add to the team table: `asgh` (Auto Scaling lifecycle hook) and `almr` (CloudWatch alarm mute rule). `eigw` is
  no longer needed (ADR 0002 superseded).
- The constitution example `tb-useast2-oecalc-history-dev` needs a patch amendment.

## Amendment (2026-12-22, stack layout)

As built, the three stacks listed in the decision were replaced by two root stacks per environment (foundation and app), see
[ADR 0009](0009-two-root-stacks.md). Names and network are unchanged.
