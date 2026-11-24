# ADR 0002: IPv6 egress-only outbound path with gateway endpoints

Status: Superseded by ADR 0007 (2026-11-12). Kept for the record; not implemented.

Reason: the owner chose a managed NAT gateway after the design review. The standard `ssm.us-east-2.amazonaws.com` and
`cloudformation.us-east-2.amazonaws.com` hosts have no AAAA record and the SSM Agent dual-stack option is off by default, so
the IPv6-only path needed per-agent configuration that was not proven.

## Context

Instances have no public IPv4 address and live in private subnets (constitution, no exceptions; the NAT instance was rejected). They
must reach EventBridge, SQS, CloudWatch Logs, Systems Manager, CloudFormation (signals), X-Ray (prod), DynamoDB, S3 and the Cognito
key set. A managed NAT gateway costs about USD 36.50 per month per AZ; interface endpoints about USD 7.30 per service per AZ (8-9
services needed).

## Decision

The VPC gets an Amazon-provided IPv6 block. Private subnets are dual-stack; their route table sends `::/0` to an egress-only internet
gateway and the S3 and DynamoDB prefix lists to gateway endpoints; there is no IPv4 default route. AWS SDK clients use the dual-stack
endpoints (`<service>.us-east-2.api.aws`), except DynamoDB and S3, which stay on IPv4 through the gateway endpoints (team rule for
DynamoDB). The instance security group allows outbound TCP 443 only.

## Consequences

- No hourly cost and no zonal component: losing one AZ does not cut egress in prod.
- Each instance has a globally unique IPv6 address that cannot be reached from the internet (outbound-only gateway, security group).
- Dual-stack endpoints were verified for every needed service except `ec2messages`; the SSM and CloudWatch agents on IPv6 are proven in
  dev at stage 4. A service that fails gets one interface endpoint (USD 7.30 per AZ) without changing the design.
- Egress to any IPv6 host on 443 is possible; the DNS Firewall rule group of the account add-ons is the planned restriction.
