import asyncio

from app import mcp_server
from app.seed import DEMO_PASSWORD
from app.tools import login
from app.config import Settings
from app.store import MemoryStore
from app.seed import seed


def _tool_names():
    return {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}


def _token(store, username):
    return login(store, Settings(model_provider="offline"), username, DEMO_PASSWORD, __import__("time").time())


def test_mcp_server_exposes_the_five_platform_tools():
    assert _tool_names() == {"tenant.current", "agent.list", "agent.ask", "document.search", "cost.report"}


def test_mcp_tool_call_uses_the_token_tenant():
    store = MemoryStore()
    seed(store)
    mcp_server.bind_store(store)
    result = asyncio.run(mcp_server.mcp.call_tool("tenant.current", {"token": _token(store, "finance-lead")}))
    assert "bu-finance" in str(result)


def test_mcp_tool_call_with_bad_token_is_refused():
    store = MemoryStore()
    seed(store)
    mcp_server.bind_store(store)
    try:
        asyncio.run(mcp_server.mcp.call_tool("agent.list", {"token": "bad.token"}))
    except Exception as exc:  # FastMCP wraps tool errors
        assert "malformed" in str(exc) or "signature" in str(exc)
    else:
        raise AssertionError("expected the bad token to be refused")


def _call(name, args):
    return asyncio.run(mcp_server.mcp.call_tool(name, args))


def test_mcp_agent_list_and_document_search_stay_in_tenant():
    store = MemoryStore()
    seed(store)
    mcp_server.bind_store(store)
    token = _token(store, "retail-lead")
    assert "retail-assistant" in str(_call("agent.list", {"token": token}))
    assert "bu-finance" not in str(_call("document.search", {"token": token, "query": "expense approval"}))


def test_mcp_agent_ask_answers_and_cost_report_is_scoped():
    store = MemoryStore()
    seed(store)
    mcp_server.bind_store(store)
    token = _token(store, "retail-lead")
    assert "returns" in str(_call("agent.ask", {"token": token, "agent_id": "retail-assistant",
                                                "message": "returns policy"})).lower()
    rows = str(_call("cost.report", {"token": token}))
    assert "bu-retail" in rows and "bu-finance" not in rows


def test_mcp_platform_user_has_no_tenant_agents():
    store = MemoryStore()
    seed(store)
    mcp_server.bind_store(store)
    try:
        _call("agent.list", {"token": _token(store, "platform-admin")})
    except Exception as exc:
        assert "no tenant agents" in str(exc)
    else:
        raise AssertionError("expected refusal")
