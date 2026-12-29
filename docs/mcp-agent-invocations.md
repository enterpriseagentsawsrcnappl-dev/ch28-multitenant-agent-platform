# MCP agent invocations

This sequence diagram shows how an MCP client calls tools in `app/mcp_server.py`. Each tool takes the caller's token, verifies it with the same `verify_token` function as the REST API, and then applies the same tenant policy checks. The `agent.ask` tool runs the full `TenantAssistant` turn, and `cost.report` applies the role rules inside `cost_report`.

```mermaid
sequenceDiagram
    participant C as MCP client
    participant M as FastMCP (app/mcp_server.py)
    participant TL as Tools (app/tools.py)
    participant AG as TenantAssistant (app/agent.py)
    participant ST as Store (app/store.py)
    C->>M: tool agent.ask(token, agent_id, message)
    M->>TL: verify_token(token) gives Claims
    M->>AG: handle(claims, agent_id, message)
    AG->>TL: same policy checks as REST: cross-tenant refusal, agent lookup, quota
    AG-->>M: Reply with answer, refused flag, reason, trace
    M-->>C: answer, refused, reason, trace
    C->>M: tool cost.report(token, tenant_id)
    M->>TL: verify_token(token) gives Claims
    M->>TL: cost_report(store, caller, tenant_id)
    TL->>ST: read usage and ledger records
    M-->>C: cost rows for the tenants the role allows
```
