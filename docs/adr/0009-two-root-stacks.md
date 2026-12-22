# ADR 0009: Two root stacks per environment (foundation and app)

Status: Accepted (owner approval of spec 004, 2026-12-19; constitution v3.0.0 section 3.2, Amendment 5). Supersedes ADR 0008
(one root stack) and its prod root protection risk acceptance (G17).

## Context

ADR 0008 put the network, data and app stacks under one root per environment. Every application deploy then updates the same
rollback unit as the VPC, the key and the history table, and a prod root delete would remove the network and the app before the
data stack failed. The other backends of the family deploy a foundation root and an app root; the owner chose the same shape.

## Decision

- Two root stacks per environment, deployed in this order: foundation `stk-useast2-oecalc-instance-foundation-<env>`
  (`templates/root-foundation.yaml`, nested `DataStack`, then `NetworkStack`, which receives `KeyArn`) and app
  `stk-useast2-oecalc-instance-app-<env>` (`templates/root-app.yaml`, nested `AppStack`). Nested templates live in
  `templates/nested/`.
- No `Export` and no `Fn::ImportValue`. Inside a root, values pass as parameters with `!GetAtt <Nested>.Outputs.<Name>`;
  between roots, the deploy script reads the foundation outputs and passes them as typed app parameters. `NatGatewayId`,
  `SwitchFunctionName` and `SwitchDlqName` hold the sentinel `none` where the resource does not exist.
- Registry `templates/stacks.json`: roots, nested stacks, foundation outputs, stack names and parameter file per environment,
  names that must not exist before a first deploy, and the prod stack policies.
- One parameter file per environment, `parameters/<env>-us-east-2.json` (`Parameters` and `Tags`); each root takes the names it
  declares. `samconfig.toml` holds build, validate and package sections only; every deployment is a change set created by the
  deploy script.
- Prod protection: the deploy script sets `stack-policy-foundation-prod.json` on the foundation root and
  `stack-policy-data-prod.json` on `DataStack` (deny replace and delete of every DynamoDB table, KMS key and backup vault of
  `DataStack`, by resource type, and of `DataStack` on the root) and reads them back. A policy names only logical ids that
  the stack has in that environment (CloudFormation refused `KeyProd` in dev; rule observed, not found in the AWS
  documentation). Prod is refused until the dev rehearsal of the nested policies has passed. No
  termination protection.

## Consequences

- An application deploy touches only the app root; the network, key and table change only with a foundation deploy.
- Two deploys per environment, in order; the foundation root is deleted only after the app root.
- Foundation output names are a contract with the app root, listed in the registry; renaming one needs both roots.
- The stack policy denies replacing or deleting the prod table, key or backup vault through an update.
- Retain policies of prod (key, backup vault) and the table deletion protection still apply.

## Alternatives considered

- Keep one root (ADR 0008): rejected by the owner (one rollback unit for app and data, no prod protection).
- Three stacks with exports: rejected in ADR 0008 (export lock).
