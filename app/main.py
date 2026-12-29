"""HTTP API for the multi-tenant agent platform. Swagger UI at /docs, OpenAPI at /openapi.json.

Authentication: `Authorization: Bearer <token>` from POST /v1/auth/login. The tenant is read from
the verified token only. Errors use the envelope {"code", "message"}.
"""

from __future__ import annotations

import time
from typing import Any

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import mcp_server
from app import tools as t
from app.agent import TenantAssistant
from app.config import Settings, get_settings
from app.llm import build_model
from app.seed import seed
from app.store import Store, build_store

app = FastAPI(
    title="Multi-Tenant Agent Platform (ch28)",
    version="0.1.0",
    description="Three business units share one agent platform. Each tenant has its own partition, quota "
                "and cost tags; a token from one tenant cannot read another tenant's data. "
                "PRD: PRD-CH28-MULTITENANT-AGENT-PLATFORM.",
)


class ErrorOut(BaseModel):
    code: str
    message: str


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=80, examples=["retail-lead"])
    password: str = Field(min_length=1, max_length=200)


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    tenant_id: str | None
    role: str
    expires_in: int


class MeOut(BaseModel):
    sub: str
    tenant_id: str | None
    role: str


class TenantIn(BaseModel):
    tenant_id: str = Field(pattern=r"^bu-[a-z0-9-]{2,30}$", examples=["bu-travel"])
    name: str = Field(min_length=1, max_length=80)
    quota_per_minute: int = Field(ge=1, le=10000)
    admin_username: str = Field(min_length=3, max_length=80)
    admin_password: str = Field(min_length=12, max_length=200)


class TenantOut(BaseModel):
    id: str
    tenant_id: str
    name: str
    quota_per_minute: int
    user_pool_group: str
    status: str


class AgentOut(BaseModel):
    id: str
    tenant_id: str
    name: str


class AgentIn(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9-]{3,40}$", examples=["returns-helper"])
    name: str = Field(min_length=1, max_length=80)


class MessageIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000, examples=["What is the returns policy?"])


class CitationOut(BaseModel):
    id: str
    title: str
    body: str


class ReplyOut(BaseModel):
    answer: str = Field(description="Masked answer built from the caller's tenant documents.")
    agent_id: str
    tenant_id: str
    refused: bool
    reason: str
    citations: list[CitationOut]
    quota_used: int | None
    quota_limit: int | None
    trace: list[str] = Field(description="Ordered steps the agent took. No personal data.")


class DocumentIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=2000)
    tenant_id: str | None = Field(default=None, description="Optional. Must match the caller's tenant.")


class DocumentOut(BaseModel):
    id: str
    tenant_id: str
    title: str
    body: str


class QuotaOut(BaseModel):
    tenant_id: str
    limit: int
    used: int
    window_seconds: int


class CostRowOut(BaseModel):
    tenant_id: str
    requests: int
    cost_usd: float
    tag_total_usd: float
    within_1_percent: bool


_state: dict[str, Any] = {}


def get_store() -> Store:
    return _state["store"]


def get_assistant() -> TenantAssistant:
    return _state["assistant"]


def get_claims(request: Request) -> t.Claims:
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise t.AuthError("bearer token is required")
    return t.verify_token(header[len("Bearer "):], get_settings(), time.time())


@app.on_event("startup")
def startup() -> None:
    settings: Settings = get_settings()
    store = build_store(settings.database_url)
    seed(store)
    _state["store"] = store
    _state["settings"] = settings
    _state["assistant"] = TenantAssistant(store, build_model(settings), settings)
    mcp_server.bind_store(store)


@app.exception_handler(t.PlatformError)
async def platform_error(request: Request, exc: t.PlatformError) -> JSONResponse:
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
    return JSONResponse(status_code=exc.status, content={"code": exc.code, "message": exc.message}, headers=headers)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    first = exc.errors()[0] if exc.errors() else {"msg": "invalid request"}
    return JSONResponse(status_code=422, content={"code": "invalid_request", "message": str(first.get("msg"))})


@app.get("/health/live", tags=["health"], summary="Liveness probe")
def live() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready", tags=["health"], summary="Readiness probe")
def ready() -> dict[str, Any]:
    settings = get_settings()
    return {"status": "ok", "model": settings.model_provider, "store": "postgres" if settings.database_url else "memory"}


@app.post("/v1/auth/login", response_model=TokenOut, tags=["auth"], summary="Log in and receive a bearer token",
          responses={401: {"model": ErrorOut}})
def login(body: LoginIn) -> TokenOut:
    settings = get_settings()
    token = t.login(get_store(), settings, body.username, body.password, time.time())
    if token is None:
        raise t.AuthError("username or password is wrong")
    claims = t.verify_token(token, settings, time.time())
    return TokenOut(access_token=token, tenant_id=claims.tenant, role=claims.role, expires_in=settings.token_ttl_seconds)


@app.get("/v1/me", response_model=MeOut, tags=["auth"], summary="The verified caller",
         responses={401: {"model": ErrorOut}})
def me(claims: t.Claims = Depends(get_claims)) -> MeOut:
    return MeOut(sub=claims.sub, tenant_id=claims.tenant, role=claims.role)


@app.post("/v1/admin/tenants", response_model=TenantOut, status_code=201, tags=["admin"],
          summary="Create a tenant with its user-pool group, quota and first admin user",
          responses={400: {"model": ErrorOut}, 401: {"model": ErrorOut}, 403: {"model": ErrorOut}, 409: {"model": ErrorOut}})
def create_tenant(body: TenantIn, claims: t.Claims = Depends(get_claims)) -> TenantOut:
    tenant = t.create_tenant(get_store(), claims, body.tenant_id, body.name, body.quota_per_minute,
                             body.admin_username, body.admin_password, get_settings())
    return TenantOut(**tenant)


@app.get("/v1/admin/tenants", response_model=list[TenantOut], tags=["admin"],
         summary="List all tenants (platform admin)", responses={401: {"model": ErrorOut}, 403: {"model": ErrorOut}})
def list_tenants(claims: t.Claims = Depends(get_claims)) -> list[TenantOut]:
    return [TenantOut(**x) for x in t.list_tenants(get_store(), claims)]


@app.get("/v1/tenants/{tenant_id}", response_model=TenantOut, tags=["tenants"],
         summary="Read one tenant. Other tenants are refused.",
         responses={401: {"model": ErrorOut}, 403: {"model": ErrorOut}, 404: {"model": ErrorOut}})
def get_tenant(tenant_id: str, claims: t.Claims = Depends(get_claims)) -> TenantOut:
    if claims.role != t.PLATFORM_ADMIN and tenant_id != claims.tenant:
        raise t.CrossTenantError("that tenant is not yours")
    tenant = t.get_tenant(get_store(), tenant_id)
    if tenant is None:
        raise t.NotFoundError("tenant not found")
    return TenantOut(**tenant)


@app.get("/v1/agents", response_model=list[AgentOut], tags=["agents"],
         summary="List the caller's tenant agents. Naming another tenant is refused.",
         responses={401: {"model": ErrorOut}, 403: {"model": ErrorOut}})
def list_agents(tenant_id: str | None = Query(default=None, description="Optional. Must be the caller's tenant."),
                claims: t.Claims = Depends(get_claims)) -> list[AgentOut]:
    if claims.tenant is None:
        raise t.ForbiddenError("platform users have no tenant agents")
    if tenant_id and tenant_id != claims.tenant:
        raise t.CrossTenantError("that tenant is not yours")
    return [AgentOut(**a) for a in t.list_agents(get_store(), claims.tenant)]


@app.post("/v1/agents", response_model=AgentOut, status_code=201, tags=["agents"],
          summary="Create an agent in the caller's tenant (tenant admin)",
          responses={401: {"model": ErrorOut}, 403: {"model": ErrorOut}, 409: {"model": ErrorOut}})
def create_agent(body: AgentIn, claims: t.Claims = Depends(get_claims)) -> AgentOut:
    return AgentOut(**t.create_agent(get_store(), claims, body.id, body.name))


@app.get("/v1/agents/{agent_id}", response_model=AgentOut, tags=["agents"],
         summary="Read one agent in the caller's tenant",
         responses={401: {"model": ErrorOut}, 404: {"model": ErrorOut}})
def get_agent(agent_id: str, claims: t.Claims = Depends(get_claims)) -> AgentOut:
    if claims.tenant is None:
        raise t.ForbiddenError("platform users have no tenant agents")
    agent = t.get_agent(get_store(), claims.tenant, agent_id)
    if agent is None:
        raise t.NotFoundError("agent not found")
    return AgentOut(**agent)


@app.post("/v1/agents/{agent_id}/messages", response_model=ReplyOut, tags=["agents"],
          summary="Ask a tenant agent a question",
          responses={401: {"model": ErrorOut}, 403: {"model": ErrorOut}, 404: {"model": ErrorOut}, 429: {"model": ErrorOut}})
def send_message(agent_id: str, body: MessageIn, claims: t.Claims = Depends(get_claims)) -> ReplyOut:
    reply = get_assistant().handle(claims, agent_id, body.message)
    return ReplyOut(
        answer=reply.answer, agent_id=reply.agent_id, tenant_id=reply.tenant_id, refused=reply.refused,
        reason=reply.reason, citations=[CitationOut(**c) for c in reply.citations],
        quota_used=reply.quota_used, quota_limit=reply.quota_limit, trace=reply.trace,
    )


@app.post("/v1/documents", response_model=DocumentOut, status_code=201, tags=["documents"],
          summary="Add a document to the caller's tenant (tenant admin)",
          responses={401: {"model": ErrorOut}, 403: {"model": ErrorOut}})
def add_document(body: DocumentIn, claims: t.Claims = Depends(get_claims)) -> DocumentOut:
    t.require_role(claims, t.TENANT_ADMIN)
    if body.tenant_id and body.tenant_id != claims.tenant:
        raise t.CrossTenantError("that tenant is not yours")
    doc = t.add_document(get_store(), claims.tenant, body.title, body.body)
    return DocumentOut(**doc)


@app.get("/v1/documents/search", response_model=list[CitationOut], tags=["documents"],
         summary="Search the caller's tenant documents", responses={401: {"model": ErrorOut}, 403: {"model": ErrorOut}})
def search_documents(q: str = Query(min_length=1, max_length=200), claims: t.Claims = Depends(get_claims)) -> list[CitationOut]:
    if claims.tenant is None:
        raise t.ForbiddenError("platform users have no tenant documents")
    return [CitationOut(**d) for d in t.search_documents(get_store(), claims.tenant, q)]


@app.get("/v1/quota", response_model=QuotaOut, tags=["quotas"],
         summary="The caller's tenant quota and requests used in the current window",
         responses={401: {"model": ErrorOut}, 403: {"model": ErrorOut}})
def quota(claims: t.Claims = Depends(get_claims)) -> QuotaOut:
    if claims.tenant is None:
        raise t.ForbiddenError("platform users have no tenant quota")
    status = t.quota_status(get_store(), claims.tenant, time.time(), get_settings())
    return QuotaOut(tenant_id=claims.tenant, **status)


@app.get("/v1/cost-report", response_model=list[CostRowOut], tags=["cost"],
         summary="Cost by tenant from cost tags. Finance sees all tenants; tenant admins see their own.",
         responses={401: {"model": ErrorOut}, 403: {"model": ErrorOut}, 404: {"model": ErrorOut}})
def cost_report(tenant_id: str | None = Query(default=None), claims: t.Claims = Depends(get_claims)) -> list[CostRowOut]:
    return [CostRowOut(**r) for r in t.cost_report(get_store(), claims, tenant_id)]
