# Functional documentation

The instance version of the calculator is a backend that implements the shared API contract. The web page calls the API host
name of its environment with the Cognito ID token; which backend answers is decided by the Route 53 weights kept in the
shared-resources repository and published by the DNS repository. `dev` was deployed from these templates and tested end to end on
2026-12-22; `prod` has never been deployed. The backend serves web traffic only while the DNS records give it weight. Its history
starts empty.

## API

Machine-readable description: [openapi.yaml](openapi.yaml).

Base paths: `/api/v1` (neutral, shared by every backend) and `/api/instance/v1` (own prefix). Both behave the same, except that
the health check exists only on the own prefix. Requests and responses are JSON.

| Method and path | Purpose |
|---|---|
| `POST /add`, `/sub`, `/mul`, `/div` | Body `{"a": <number or numeric string>, "b": ...}`. Returns `200` with `calculation_id`, `operation`, `a`, `b`, `result` (strings) and `backend` (`instance`) |
| `GET /history?limit=<n>&cursor=<opaque>` | Newest first: `items` (`calculation_id`, `operation`, `a`, `b`, `result`, `occurred_at`) and `next_cursor` (`null` at the end). `limit` defaults to 20 and is capped at 100; history items carry no `backend` |
| `GET /api/instance/v1/health` | No token. `200 {"status": "ok"}`, or `503 {"status": "unavailable"}` when the history worker of the instance has shown no sign of life for too long |
| `OPTIONS` on each operation and on history | CORS preflight, no token |

Operands are computed with `Decimal`: absolute value at most `1e15`, at most 15 decimal places. A request body larger than
16 KiB is refused. Every response of the API carries `Access-Control-Allow-Origin` with the value of `ALLOWED_ORIGIN` (dev and
prod: the web page origin; `*` is accepted outside prod).

## Access

Every method except the preflight and the health check needs `Authorization: Bearer <Cognito ID token>`. The API itself
verifies the RS256 signature against the pool key set, the issuer and the expiry, and requires `token_use` = `id` and `aud`
equal to the app client id ([ADR 0001](adr/0001-public-alb-edge-with-token-verified-in-the-api.md)).

## Errors

Shape: `{"error": {"code", "message", "request_id"}}`.

| Status | Code | When | Notifies the owner |
|---|---|---|---|
| 400 | `VALIDATION_ERROR` | Body missing, too large, not a JSON object, or without `a` or `b` | No |
| 400 | `INVALID_OPERAND` | Not a number, not finite, out of range or too precise | No |
| 400 | `DIVISION_BY_ZERO` | Divisor is zero | No |
| 400 | `RESULT_OUT_OF_RANGE` | The arithmetic overflowed | No |
| 400 | `INVALID_QUERY` | Bad `limit` (not an integer, below 1) or bad `cursor` | No |
| 401 | `UNAUTHORIZED` | Missing or invalid token | No |
| 404, 405 | `NOT_FOUND`, `METHOD_NOT_ALLOWED` | Unknown route or method | No |
| 500 | `INTERNAL_ERROR` | Unexpected or infrastructure failure; generic message | Yes (e-mail) |

Errors produced by the load balancer itself (for example when no instance is healthy) do not have this shape.

## History flow

1. `POST` computes the result and publishes `CalculationPerformed` to the event bus. If publishing fails, the answer is `500`
   and the calculation is not reported as done.
2. A rule sends the event to the history queue.
3. The worker on an instance reads the queue and writes the row to DynamoDB. Writing the same `calculation_id` again keeps one
   row. After 3 failed receives the message goes to the dead-letter queue (alarm).

The history is therefore eventually consistent: a new calculation may not appear in the very next `GET /history`.

The history is shared: no user identifier is stored and every signed-in user can read all calculations, as in the reference
backend.

## Notifications

E-mail through the alerts topic (the address must confirm the subscription): alarms, internal errors, unsuccessful instance
launch or termination, rollback of the app stack, and failed backup jobs (prod). The alarms are listed in
[architecture.md](architecture.md).

## Dev night window

In dev the outbound path is removed from 22:00 to 08:00 (America/Panama). At night, calculations answer `500`, internal errors
are not mailed, logs wait on the instance disk, and Session Manager and deployments are unavailable. The health check is local,
and history reads use a gateway endpoint; they are expected to work while the API process holds the Cognito keys in memory (a
process without them cannot fetch them at night and answers `401`). No night window had been observed when `dev` was tested on
2026-12-22.
