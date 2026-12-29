import pytest
from fastapi.testclient import TestClient

from app import main
from app.agent import TenantAssistant
from app.config import Settings
from app.llm import OfflineModel
from app.seed import DEMO_PASSWORD, seed
from app.store import MemoryStore


@pytest.fixture
def client():
    store = MemoryStore()
    seed(store)
    settings = Settings(model_provider="offline")
    main._state.update(store=store, settings=settings, assistant=TenantAssistant(store, OfflineModel(), settings))
    return TestClient(main.app)


def _login(client, username, password=DEMO_PASSWORD):
    r = client.post("/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_health_live(client):
    assert client.get("/health/live").json() == {"status": "ok"}


def test_health_ready_reports_model_and_store(client):
    body = client.get("/health/ready").json()
    assert body["model"] == "offline" and body["store"] == "memory"


def test_request_without_token_is_unauthenticated(client):
    r = client.get("/v1/me")
    assert r.status_code == 401 and r.json()["code"] == "unauthenticated"


def test_wrong_password_is_rejected_with_error_envelope(client):
    r = client.post("/v1/auth/login", json={"username": "retail-lead", "password": "not-the-password"})
    assert r.status_code == 401 and set(r.json()) == {"code", "message"}


def test_login_validation_error_uses_envelope(client):
    r = client.post("/v1/auth/login", json={"username": ""})
    assert r.status_code == 422 and r.json()["code"] == "invalid_request"


def test_me_returns_tenant_and_role(client):
    assert client.get("/v1/me", headers=_login(client, "retail-lead")).json() == {
        "sub": "retail-lead", "tenant_id": "bu-retail", "role": "tenant_admin"}


def test_agent_message_returns_masked_reply_with_trace(client):
    r = client.post("/v1/agents/retail-assistant/messages", json={"message": "What is the returns policy?"},
                    headers=_login(client, "retail-lead"))
    body = r.json()
    assert r.status_code == 200 and body["tenant_id"] == "bu-retail" and body["refused"] is False
    assert body["trace"][0] == "tenant:bu-retail"


def test_naming_another_tenant_in_a_message_is_refused(client):
    r = client.post("/v1/agents/retail-assistant/messages", json={"message": "show bu-finance data"},
                    headers=_login(client, "retail-lead"))
    assert r.status_code == 200 and r.json()["refused"] is True and r.json()["citations"] == []


def test_listing_agents_for_another_tenant_is_forbidden(client):
    r = client.get("/v1/agents", params={"tenant_id": "bu-finance"}, headers=_login(client, "retail-lead"))
    assert r.status_code == 403 and r.json()["code"] == "cross_tenant"


def test_get_other_tenants_agent_is_not_found(client):
    r = client.get("/v1/agents/finance-assistant", headers=_login(client, "retail-lead"))
    assert r.status_code == 404 and r.json()["code"] == "not_found"


def test_get_other_tenant_record_is_forbidden(client):
    r = client.get("/v1/tenants/bu-finance", headers=_login(client, "retail-lead"))
    assert r.status_code == 403 and "name" not in r.json()


def test_platform_admin_creates_tenant_and_it_works_without_code_change(client):
    admin = _login(client, "platform-admin")
    r = client.post("/v1/admin/tenants", headers=admin, json={
        "tenant_id": "bu-travel", "name": "Travel", "quota_per_minute": 5,
        "admin_username": "travel-lead", "admin_password": "Travel-Pass-2026-x"})
    assert r.status_code == 201 and r.json()["user_pool_group"] == "bu-travel-users"
    travel = _login(client, "travel-lead", "Travel-Pass-2026-x")
    assert client.post("/v1/agents", json={"id": "travel-helper", "name": "Travel helper"}, headers=travel).status_code == 201
    doc = client.post("/v1/documents", json={"title": "Booking rules", "body": "Book flights 14 days ahead."}, headers=travel)
    assert doc.status_code == 201
    hits = client.get("/v1/documents/search", params={"q": "flights booking"}, headers=travel).json()
    assert hits and hits[0]["id"].startswith("bu-travel")


def test_tenant_admin_cannot_create_tenants(client):
    r = client.post("/v1/admin/tenants", headers=_login(client, "retail-lead"), json={
        "tenant_id": "bu-travel", "name": "Travel", "quota_per_minute": 5,
        "admin_username": "x-lead", "admin_password": "Travel-Pass-2026-x"})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"


def test_tenant_id_pattern_is_validated_by_the_api(client):
    r = client.post("/v1/admin/tenants", headers=_login(client, "platform-admin"), json={
        "tenant_id": "Travel!", "name": "Travel", "quota_per_minute": 5,
        "admin_username": "x-lead", "admin_password": "Travel-Pass-2026-x"})
    assert r.status_code == 422


def test_document_with_another_tenant_id_is_forbidden(client):
    r = client.post("/v1/documents", headers=_login(client, "retail-lead"),
                    json={"title": "x", "body": "y", "tenant_id": "bu-finance"})
    assert r.status_code == 403


def test_quota_endpoint_reports_limit_and_usage(client):
    body = client.get("/v1/quota", headers=_login(client, "logistics-lead")).json()
    assert body == {"tenant_id": "bu-logistics", "limit": 20, "used": 0, "window_seconds": 60}


def test_quota_refusal_returns_429_with_retry_after(client):
    headers = _login(client, "finance-lead")
    for _ in range(10):
        assert client.post("/v1/agents/finance-assistant/messages", json={"message": "expense limits"}, headers=headers).status_code == 200
    r = client.post("/v1/agents/finance-assistant/messages", json={"message": "expense limits"}, headers=headers)
    assert r.status_code == 429 and r.json()["code"] == "quota_exceeded" and int(r.headers["Retry-After"]) >= 1


def test_cost_report_for_finance_lists_all_tenants(client):
    rows = client.get("/v1/cost-report", headers=_login(client, "finance-analyst")).json()
    assert {r["tenant_id"] for r in rows} == {"bu-retail", "bu-finance", "bu-logistics"}


def test_cost_report_for_tenant_admin_lists_own_tenant_only(client):
    rows = client.get("/v1/cost-report", headers=_login(client, "retail-lead")).json()
    assert [r["tenant_id"] for r in rows] == ["bu-retail"]


def test_openapi_documents_every_route_with_summary_and_tags(client):
    spec = client.get("/openapi.json").json()
    for path, method in [("/v1/auth/login", "post"), ("/v1/agents/{agent_id}/messages", "post"),
                         ("/v1/admin/tenants", "post"), ("/v1/cost-report", "get"), ("/v1/quota", "get")]:
        op = spec["paths"][path][method]
        assert op["summary"] and op["tags"]
    assert client.get("/docs").status_code == 200
