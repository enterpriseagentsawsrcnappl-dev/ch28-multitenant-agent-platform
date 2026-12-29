# Architecture

This diagram shows the components of the multi-tenant agent platform and how they relate. The REST API and the MCP server both use the same tools and the same `TenantAssistant`, and every record is stored in a partition named by tenant ID. Identity, quotas and the cost ledger are local stand-ins for Amazon Cognito, Amazon API Gateway usage plans and AWS Cost Explorer.

```mermaid
flowchart LR
    CL["Client with Bearer token"] --> API["FastAPI app (app/main.py)"]
    MC["MCP client with token argument"] --> MCP["FastMCP server (app/mcp_server.py)"]
    API --> TL["Tools (app/tools.py): identity, tenants, quotas, documents, cost"]
    MCP --> TL
    API --> AG["TenantAssistant (app/agent.py)"]
    MCP --> AG
    AG --> TL
    AG --> AM["AnswerModel (app/llm.py)"]
    AM -.-> BM["BedrockModel, optional Amazon Bedrock"]
    TL --> IDN["Local identity stand-in for Amazon Cognito (HMAC tokens, PBKDF2)"]
    TL --> QT["In-app sliding-window quota stand-in for API Gateway usage plans"]
    TL --> ST["Store partitioned by tenant ID (app/store.py)"]
    ST --> PG[("PostgreSQL records, stand-in for Amazon DynamoDB partitions")]
```
