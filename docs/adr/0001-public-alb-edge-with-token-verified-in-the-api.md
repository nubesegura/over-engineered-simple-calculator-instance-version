# ADR 0001: Public load balancer edge, token verified in the API process

Status: Proposed (2026-11-12, stage 5 design of spec 001; edge chosen by the owner)

## Context

The backend must answer on the shared host `api.<web domain>` through the weighted alias records of the shared-resources
repository, keep the `sls` contract (standard error body and CORS header on every answer, including 401) and be covered in prod by
a regional web ACL. Candidates: an internet-facing Application Load Balancer, or API Gateway (REST or HTTP API) with a VPC
link to a private load balancer.

## Decision

An internet-facing ALB (`alb-useast2-oecalc-instance-<env>`, HTTPS 443 only, `ELBSecurityPolicy-TLS13-1-2-2021-06`, certificate from
`/oecalc/<env>/api-certificate-arn`) forwards every path to the instances. The API process verifies the Cognito ID token (signature
against the cached pool keys, issuer, expiry, `token_use`, `aud`). The ALB `jwt-validation` action is not used. No web ACL is associated in spec 001: no regional web ACL exists in the baseline (deviation DEV-02, backlog IB-03);
the template keeps an optional `WebAclArn` parameter (empty) so IB-03 only sets it. This repository creates no web ACL or rule. The stack publishes
the ALB DNS name and canonical hosted zone ID in `/oecalc/<env>/api-backends/instance/{dns-name,hosted-zone-id}`.

## Consequences

- Same pattern as the `ecs` backend for the shared alias; no API Gateway custom domain, which the `sls` backend already holds for the
  same host in the same account and region.
- 401 answers keep the standard body and CORS header; the `jwt-validation` 401 cannot be customized.
- Instances need outbound HTTPS to the pool keys (ADR 0007).
- Until IB-03, prod has no web firewall or rate rule; the maximum instance count (4) bounds cost under abuse. Unauthenticated requests reach the instances (cheap rejection in process).
- Fixed cost: ALB hours and two public IPv4 addresses in each environment.
