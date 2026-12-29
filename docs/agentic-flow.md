# Agentic flow

This state diagram shows the turn loop in `TenantAssistant.handle`. The tenant is fixed by the verified token for the whole turn, and each refusal or error ends the turn before any answer is built. The assistant has no tool that changes roles, quotas or tenants.

```mermaid
stateDiagram-v2
    [*] --> Verified: token verified, tenant fixed
    Verified --> Denied: platform user with no tenant
    Verified --> Refused: message names another tenant
    Verified --> AgentLookup: tenant partition
    AgentLookup --> NotFound: agent not in own partition
    AgentLookup --> QuotaCheck: agent found
    QuotaCheck --> Throttled: over quota, 429
    QuotaCheck --> Retrieved: within quota, search own documents
    Retrieved --> Answered: answer, mask, record usage
    Denied --> [*]
    Refused --> [*]
    NotFound --> [*]
    Throttled --> [*]
    Answered --> [*]
```
