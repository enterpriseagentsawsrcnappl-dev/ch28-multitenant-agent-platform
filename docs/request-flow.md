# Request flow

This diagram follows one tenant chat message from the REST API through the token check, the tenant policy checks, the quota, the answer model and the usage record, and back as a reply. The tenant comes only from the verified token, so a message that names another tenant is refused. A caller over quota receives a 429 before any answer is built.

```mermaid
sequenceDiagram
    participant C as Client
    participant API as FastAPI (app/main.py)
    participant TL as Tools (app/tools.py)
    participant AG as TenantAssistant (app/agent.py)
    participant AM as AnswerModel (app/llm.py)
    participant ST as Store (app/store.py)
    C->>API: POST /v1/agents/agent_id/messages with Bearer token
    API->>TL: verify_token gives Claims with tenant and role
    API->>AG: handle(claims, agent_id, message)
    AG->>TL: tenant_mentions(message) checked against own tenant
    AG->>TL: get_agent in own tenant partition
    AG->>TL: check_quota sliding window
    TL->>ST: read and update quota window
    alt over quota
        TL-->>API: QuotaExceededError
        API-->>C: 429 with Retry-After
    else within quota
        AG->>TL: search_documents in own partition
        TL->>ST: list tenant document records
        AG->>AM: answer(message, passages)
        AG->>TL: mask_sensitive(answer)
        AG->>TL: record_usage (usage event and tag ledger)
        TL->>ST: write usage and ledger records
        AG-->>API: Reply with citations and quota
        API-->>C: 200 ReplyOut JSON
    end
```
