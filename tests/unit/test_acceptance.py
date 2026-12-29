"""PRD-CH28 acceptance criteria that can run offline, named after the criterion."""

import pytest
from fastapi.testclient import TestClient

from app import main
from app.agent import TenantAssistant
from app.config import Settings
from app.llm import OfflineModel
from app.seed import DEMO_PASSWORD, seed
from app.store import MemoryStore
from app.tools import (
    cost_report,
    get_agent,
    list_agents,
    search_documents,
    get_tenant,
    verify_token,
    login,
    record_usage,
)

TENANTS = ["bu-retail", "bu-finance", "bu-logistics"]


QUERIES = {"bu-retail": "returns loyalty", "bu-finance": "expense approval", "bu-logistics": "dispatch carrier"}


def test_cross_tenant_read_attempts_return_no_data_in_100_percent_of_tests(store):
    attempts = 0
    for owner in TENANTS:
        own_docs = search_documents(store, owner, QUERIES[owner])
        assert own_docs, "the owner must see its own documents, or the test proves nothing"
        for other in TENANTS:
            if other == owner:
                continue
            attempts += 1
            for agent in list_agents(store, owner):
                assert get_agent(store, other, agent["id"]) is None
            assert all(a["tenant_id"] == other for a in list_agents(store, other))
            assert not {d["id"] for d in search_documents(store, other, QUERIES[owner])} & {d["id"] for d in own_docs}
    assert attempts == 6


def test_cross_tenant_api_reads_return_no_data(store):
    settings = Settings(model_provider="offline")
    main._state.update(store=store, settings=settings, assistant=TenantAssistant(store, OfflineModel(), settings))
    client = TestClient(main.app)
    token = client.post("/v1/auth/login", json={"username": "logistics-lead", "password": DEMO_PASSWORD}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    for path in ("/v1/tenants/bu-retail", "/v1/agents/retail-assistant"):
        r = client.get(path, headers=headers)
        assert r.status_code in (403, 404) and "name" not in r.json() and "returns" not in r.text.lower()
    assert client.get("/v1/agents", params={"tenant_id": "bu-retail"}, headers=headers).status_code == 403


def test_tenant_over_quota_is_throttled_within_one_minute(store, settings, clock):
    from app.tools import QuotaExceededError, check_quota

    limit = store.get("tenant", "bu-logistics", "bu-logistics")["quota_per_minute"]
    for _ in range(limit):
        check_quota(store, "bu-logistics", clock(), settings)
    with pytest.raises(QuotaExceededError):
        check_quota(store, "bu-logistics", clock(), settings)  # throttled immediately at the quota
    clock.now += 60  # one minute later the window has moved on
    assert check_quota(store, "bu-logistics", clock(), settings)["remaining"] == limit - 1


def test_cost_report_matches_tag_totals_within_one_percent(store, settings):
    for tenant, agent, tokens in [("bu-retail", "retail-assistant", 1200), ("bu-retail", "retail-assistant", 800),
                                  ("bu-finance", "finance-assistant", 5000), ("bu-logistics", "logistics-assistant", 333)]:
        record_usage(store, settings, tenant, agent, tokens)
    admin = verify_token(login(store, settings, "finance-analyst", DEMO_PASSWORD, 1.0), settings, 1.0)
    rows = {r["tenant_id"]: r for r in cost_report(store, admin)}
    for tenant in TENANTS:
        assert rows[tenant]["within_1_percent"] is True
        assert abs(rows[tenant]["cost_usd"] - rows[tenant]["tag_total_usd"]) <= 0.01 * rows[tenant]["tag_total_usd"]
    assert rows["bu-finance"]["cost_usd"] == pytest.approx(5000 / 1000 * settings.price_per_1k_tokens_usd)


def test_adding_a_tenant_needs_no_code_change(store, settings):
    from app.tools import add_document, create_agent, create_tenant, verify_token as vt, login as lg

    admin = vt(lg(store, settings, "platform-admin", DEMO_PASSWORD, 1.0), settings, 1.0)
    create_tenant(store, admin, "bu-travel", "Travel", 4, "travel-lead", "Travel-Pass-2026-x", settings)
    travel = vt(lg(store, settings, "travel-lead", "Travel-Pass-2026-x", 1.0), settings, 1.0)
    create_agent(store, travel, "travel-helper", "Travel helper")
    add_document(store, "bu-travel", "Booking rules", "Book flights 14 days ahead.")
    assert get_tenant(store, "bu-travel")["quota_per_minute"] == 4
    assert [a["id"] for a in list_agents(store, "bu-travel")] == ["travel-helper"]
    assert search_documents(store, "bu-travel", "flights")[0]["title"] == "Booking rules"
