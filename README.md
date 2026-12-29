# Multi-Tenant Agent Platform (ch28)

A small platform where three business units (Retail, Finance Operations, Logistics) share one agent
service. Each tenant has its own data partition, its own request quota and its own cost tags. A token
issued to one tenant cannot read another tenant's data, and an agent cannot change its tenant.

PRD: [PRD-CH28-MULTITENANT-AGENT-PLATFORM](../../../PRDs/PRD-CH28-MULTITENANT-AGENT-PLATFORM.md)

All data is synthetic. Demo passwords are local-only values for the compose stack, not credentials.

## Architecture

```
client --Bearer token--> FastAPI (app/main.py)          MCP client --token arg--> FastMCP (app/mcp_server.py)
                              |                                   |
                              +----------- app/tools.py ----------+   (same functions for REST and MCP)
                                  identity  (Cognito stand-in: HMAC tokens, PBKDF2 passwords)
                                  tenants   (create_tenant: group, quota, first admin; no code change)
                                  quotas    (sliding window per tenant, 429 + Retry-After)
                                  documents (search and add, always inside the caller's partition)
                                  cost      (usage events + tag ledger, cost_report)
                              |
                       app/agent.py  TenantAssistant: plain loop, no LangGraph (no approval gate in the PRD)
                              |
                       app/store.py  partition = tenant ID (MemoryStore in tests, PostgresStore in compose)
```

- **Tenant identity** comes only from the verified token. A message or body naming another tenant is refused.
- **Partitions**: every record is stored under its tenant ID. A read in another tenant's partition returns nothing.
- **Agent**: retrieves from the caller's documents, answers (`OfflineModel` by default, `BedrockModel` when configured), masks
  emails, phones and card numbers, records usage. It has no tool that changes roles, quotas or tenants.
- **Quota**: `quota_per_minute` per tenant, counted in a 60-second sliding window. Over quota gives HTTP 429 and `Retry-After`.
- **Cost**: each agent turn writes a usage event and updates a ledger keyed by the cost tag `tenant/agent`.
  `GET /v1/cost-report` compares the two (`within_1_percent`).

## Endpoints

Swagger UI: http://localhost:19028/docs. OpenAPI: http://localhost:19028/openapi.json.
Errors use `{"code", "message"}`.

| Method | Path | Who | Purpose |
|---|---|---|---|
| POST | `/v1/auth/login` | anyone | Log in; returns a bearer token |
| GET | `/v1/me` | any user | Verified caller (sub, tenant, role) |
| POST | `/v1/admin/tenants` | platform admin | Create tenant: user-pool group, quota, first admin |
| GET | `/v1/admin/tenants` | platform admin | List tenants |
| GET | `/v1/tenants/{tenant_id}` | own tenant or platform admin | Read a tenant (other tenants: 403) |
| GET | `/v1/agents` | tenant user | List own agents (`tenant_id` of another tenant: 403) |
| POST | `/v1/agents` | tenant admin | Create an agent in own tenant |
| GET | `/v1/agents/{agent_id}` | tenant user | Read own agent (other tenants' agents: 404) |
| POST | `/v1/agents/{agent_id}/messages` | tenant user | Ask the tenant agent (quota applies) |
| POST | `/v1/documents` | tenant admin | Add a document to own tenant (masked) |
| GET | `/v1/documents/search?q=` | tenant user | Search own documents |
| GET | `/v1/quota` | tenant user | Quota limit and requests in the current window |
| GET | `/v1/cost-report` | finance, platform admin (all); tenant admin (own) | Cost by tenant from cost tags |
| GET | `/health/live`, `/health/ready` | anyone | Probes |

## MCP tools

Served by `python -m app.mcp_server` (stdio). Each tool takes the caller's `token`.

- `tenant.current`, `agent.list`, `agent.ask`, `document.search`, `cost.report`

## Run with Docker Compose

```
docker compose up --build
```

- API: http://localhost:19028 (Swagger at `/docs`)
- Postgres with pgvector: `localhost:25028` (database `tenant`)

Demo users (password `Demo-Pass-2026-local`): `platform-admin`, `finance-analyst`, `retail-lead`, `finance-lead`, `logistics-lead`.

Example:
```
TOKEN=$(curl -s -X POST localhost:19028/v1/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"retail-lead","password":"Demo-Pass-2026-local"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
curl -H "Authorization: Bearer $TOKEN" localhost:19028/v1/me
```

## Tests

Unit tests run offline, with no AWS credentials and no Docker:

```
python -m pytest -q tests/unit --cov=app --cov-report=term
```

Result on the final code: **57 passed**, **94% line coverage** of `app/`. The excluded branches are marked
`# pragma: no cover`: `PostgresStore` and `build_store` (exercised by the compose check), and `BedrockModel`
(needs AWS credentials).

Test files: `test_tools.py` (identity, quotas, cost, tenants, masking), `test_agent.py` (agent decision paths),
`test_api.py` (status codes, envelope, OpenAPI, quota 429), `test_mcp.py` (tool list and calls),
`test_acceptance.py` (PRD acceptance criteria, named after the criterion).

PRD acceptance criteria covered offline:
- `test_cross_tenant_read_attempts_return_no_data_in_100_percent_of_tests`
- `test_tenant_over_quota_is_throttled_within_one_minute` (fake clock)
- `test_cost_report_matches_tag_totals_within_one_percent`
- `test_adding_a_tenant_needs_no_code_change` (also exercised through the API in `test_api.py`)

## Verified with Docker Compose

Checked on this machine. `docker compose up -d --build`, then the calls below, then `docker compose down`.

| Call | Result |
|---|---|
| `GET /health/live` | `{"status":"ok"}` HTTP 200 |
| `POST /v1/auth/login` (retail-lead) | token issued |
| `GET /v1/me` | `{"sub":"retail-lead","tenant_id":"bu-retail","role":"tenant_admin"}` HTTP 200 |
| `POST /v1/agents/retail-assistant/messages` | answer from Retail documents, email masked, `quota:1/30`, HTTP 200 |
| `GET /v1/agents/finance-assistant` (other tenant) | `{"code":"not_found"}` HTTP 404 |
| `GET /v1/quota` | `{"limit":30,"used":1,"window_seconds":60}` HTTP 200 |
| `GET /openapi.json` | paths for all routes above |

## Not exercised

Not called by the unit tests, and not verified on AWS:
- **Amazon Cognito**: replaced by a local HMAC token and password store. No user pool, no JWKS, no Cognito group sync.
- **AWS IAM** (tenant-scoped roles): not implemented. Authorization is in the application code.
- **Amazon DynamoDB**: replaced by partitions in the store. The compose stack uses Postgres, not DynamoDB.
- **AWS Lambda**: not deployed. The app runs as a container.
- **AWS Cost Explorer**: replaced by a local tag ledger. Nothing calls the Cost Explorer API, so the 1% match is against the local ledger only.
- **Amazon API Gateway** (usage plans, throttling): replaced by an in-app sliding-window quota. The quota is per process, so it is not shared between replicas.
- **Amazon Bedrock** (`BedrockModel`): written, not exercised. Requires AWS credentials and `TENANT_MODEL_PROVIDER=bedrock`.
- **Encryption in transit and at rest**: not configured in the compose stack.
- **PRD Week 2 items**: AWS infrastructure as code, dashboards, runbook, and running the acceptance tests in an AWS account. Not done.
- **Load**: the quota criterion was checked with a fake clock and a few local requests, not under load.
- Production readiness is not claimed.
