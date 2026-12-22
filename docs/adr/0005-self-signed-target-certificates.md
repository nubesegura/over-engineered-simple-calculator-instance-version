# ADR 0005: Self-signed certificates between the load balancer and the instances

Status: Accepted (owner approval 2026-11-13). Proposed (2026-11-12, stage 5 design of spec 001; exception DEV-04 accepted by the owner)

## Context

Team control ELB-09 requires a secure target protocol (HTTPS), and the team ACM rule allows private certificates only from the team
Private CA, which costs between about USD 50 and 400 per month per CA. The `ecs` backend solved the same question in its ADR 0005.

## Decision

Each instance generates an RSA 2048 self-signed certificate (ECDSA on the ALB-to-target hop is not verified) valid one day
at boot (the ALB validates neither the issuer nor the expiry of target certificates, so a long-lived instance keeps working), kept in a tmpfs directory readable only by the
service user. Uvicorn serves HTTPS on 8443; the target group uses HTTPS. The load balancer does not validate target certificates.

## Consequences

Encryption in transit inside the VPC without certificate management or cost. The certificate does not authenticate the hop; only the
load balancer security group can reach port 8443. Recorded as exception DEV-04 to the private-certificate rule.
