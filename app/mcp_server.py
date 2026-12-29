"""MCP server exposing the tenant platform tools (Model Context Protocol, official Python SDK / FastMCP).

Run over stdio for an MCP client:  python -m app.mcp_server
Every tool takes the caller's bearer token and verifies it. The tenant comes only from that token.
"""

from __future__ import annotations

import time
from typing import Any

from mcp.server.fastmcp import FastMCP

from app import tools as platform_tools
from app.agent import TenantAssistant
from app.config import get_settings
from app.llm import build_model
from app.store import Store, build_store

mcp = FastMCP("tenant-platform")
_store: Store | None = None


def bind_store(store: Store) -> None:
    global _store
    _store = store


def _s() -> Store:
    global _store
    if _store is None:
        bind_store(build_store(get_settings().database_url))
    assert _store is not None
    return _store


def _caller(token: str) -> platform_tools.Claims:
    return platform_tools.verify_token(token, get_settings(), time.time())


@mcp.tool(name="tenant.current")
def tenant_current(token: str) -> dict[str, Any]:
    """The tenant and role of the verified caller."""
    c = _caller(token)
    return {"sub": c.sub, "tenant_id": c.tenant, "role": c.role}


@mcp.tool(name="agent.list")
def agent_list(token: str) -> list[dict[str, Any]]:
    """Assistant agents owned by the caller's tenant."""
    c = _caller(token)
    if c.tenant is None:
        raise platform_tools.ForbiddenError("platform users have no tenant agents")
    return platform_tools.list_agents(_s(), c.tenant)


@mcp.tool(name="agent.ask")
def agent_ask(token: str, agent_id: str, message: str) -> dict[str, Any]:
    """Ask a tenant agent a question. Answers come only from the caller's tenant documents."""
    c = _caller(token)
    assistant = TenantAssistant(_s(), build_model(get_settings()), get_settings())
    reply = assistant.handle(c, agent_id, message)
    return {"answer": reply.answer, "refused": reply.refused, "reason": reply.reason, "trace": reply.trace}


@mcp.tool(name="document.search")
def document_search(token: str, query: str) -> list[dict[str, Any]]:
    """Search the caller's tenant documents."""
    c = _caller(token)
    if c.tenant is None:
        raise platform_tools.ForbiddenError("platform users have no tenant documents")
    return platform_tools.search_documents(_s(), c.tenant, query)


@mcp.tool(name="cost.report")
def cost_report(token: str, tenant_id: str | None = None) -> list[dict[str, Any]]:
    """Cost by tenant from cost tags. Finance sees all tenants; tenant admins see their own."""
    return platform_tools.cost_report(_s(), _caller(token), tenant_id)


if __name__ == "__main__":
    mcp.run()
