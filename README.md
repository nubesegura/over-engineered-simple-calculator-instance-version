# Over-Engineered Simple Calculator - Instance Version

Backend of the Over-Engineered Simple Calculator that runs the shared calculator core on virtual machine instances with
automatic scaling.

Status: **built, not deployed yet.**

## Architecture in short

Application Load Balancer (HTTPS) to an Auto Scaling group of Graviton instances in private subnets. Each instance runs the API
(which verifies the Cognito ID token) and a history worker. Calculations go through EventBridge and SQS into DynamoDB.
CloudFormation, two root stacks per environment (foundation, then app), `us-east-2`.

- The cloud-agnostic core lives in `core/`; `aws/` holds the AWS code and infrastructure; `azure/` is reserved for a later replica.
- The API keeps the family contract under `/api/v1`, plus its own prefix `/api/instance/v1`.

## Documentation

| Document | Contents |
|---|---|
| [docs/functional.md](docs/functional.md) | API, errors, history flow |
| [docs/technical.md](docs/technical.md) | Code layout, checks, configuration, deploy, runbook, troubleshooting |
| [docs/architecture.md](docs/architecture.md) | Stacks, resource inventory, dependencies, cost drivers |
| [docs/adr/](docs/adr/) | Architecture decisions |
| [docs/improvement-backlog.md](docs/improvement-backlog.md) | Planned follow-up work |

Diagrams: AWS components ([PNG](docs/architect_components.png), [draw.io](docs/architect_components.drawio)) and layers
([PNG](docs/architect_layers.png), [draw.io](docs/architect_layers.drawio)).
Animations (open in a browser): [architecture scenarios](docs/architecture-scenarios.html),
[GitHub Actions pipelines](docs/workflows-flow-animation.html).

## Local checks

```bash
bash scripts/ci_local.sh            # every CI job
bash scripts/ci_local.sh docs       # one job
```

Needs the Python version in `scripts/ci/versions.env`, git, curl and jq. No AWS credentials are used.

## Deployment

GitHub Actions: `Deploy DEV` (from `develop`) and `Deploy PROD` (from `main`), manual or on push when the repository variable
`DEPLOY_ON_PUSH` is `true`; `Destroy DEV` is manual. Modes, order and runbook: [docs/technical.md](docs/technical.md).
