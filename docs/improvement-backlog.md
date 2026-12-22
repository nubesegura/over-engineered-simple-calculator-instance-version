# Improvement backlog

Items accepted for later work. Each item names its origin and the condition to start it.

| Id | Item | Origin | Start when |
|---|---|---|---|
| IB-01 | Replicate the AWS infrastructure of spec 001 with Terraform + Terragrunt (dev and prod, multi-region hierarchy under `aws/terraform/environments/<env>/<region>/...`), keeping parity with the CloudFormation templates (foundation and app root stacks, [ADR 0009](adr/0009-two-root-stacks.md)) and a single `IAC_TOOL` switch (`cloudformation` default, `terraform`) in the deployment workflows, as in over-engineered-simple-calculator-aws-sls-version. | Owner request, 2026-11-12 | Condition met on 2026-12-22 (deployed and verified in dev). Start deferred by the owner until the container backend is deployed in dev with Terraform |
| IB-02 | Azure replica of this backend (compute on Azure Virtual Machine Scale Sets with autoscale) under the reserved `azure/` root, starting with a migration brief of this repository. | Owner request, 2026-11-12 | Spec 001 closed; IB-01 recommended first so both clouds share Terraform |
| IB-03 | Regional web ACL for the load balancer of this backend, owned by the accounts baseline repository. | Owner decision, 2026-11-12 | Before prod receives public traffic weight |
| IB-04 | Outbound domain filtering for the VPC of this backend (account add-ons). | Owner decision, 2026-11-13 | The add-ons DNS Firewall is confirmed in both accounts |
| IB-05 | Closed (2026-12-22): the artifacts bucket name is published as the SSM parameter `/addons/org/sam-artifacts/bucket-name` and the deploy scripts read it; the `ARTIFACTS_BUCKET_NAME` variable is no longer used (spec 004, [ADR 0004](adr/0004-s3-bundle-and-cloudformation-rolling-update.md)). Proven by the dev deployment of 2026-12-22. | Owner decision, 2026-11-13 | Done |
| IB-06 | End-to-end request trace in prod: continue the API trace through EventBridge and SQS to the history worker and the history write (trace context carried in the event and the message, worker spans joined to the request trace). Spec 001 delivers API-level traces only (requirement 9.7 as amended on 2026-11-13); until then the path is followed with the correlation id. Propagation through EventBridge and SQS is not verified. | Owner decision, 2026-11-13 | Spec 001 deployed and verified in prod; first prove the propagation in dev |
| IB-07 | Align the operand validation of the `calculator_core` of the sls backend with this backend. | Owner decision, 2026-11-13 | Any time; a change in the sls repository |
