import pytest

from app.seed import DEMO_PASSWORD
from app.tools import (
    AuthError,
    ConflictError,
    CrossTenantError,
    ForbiddenError,
    PlatformError,
    QuotaExceededError,
    add_document,
    check_quota,
    cost_report,
    create_agent,
    create_tenant,
    get_agent,
    list_agents,
    login,
    mask_sensitive,
    record_usage,
    search_documents,
    verify_token,
    issue_token,
    list_tenants,
)


def test_emails_phones_and_cards_are_masked():
    masked = mask_sensitive("mail ops@example.test or call +44 20 1234 5678, card 4111 1111 1111 1111")
    assert "ops@example.test" not in masked
    assert "1234 5678" not in masked
    assert "4111 1111" not in masked and masked.endswith("1111")


def test_login_returns_token_and_wrong_password_returns_none(store, settings, clock):
    assert login(store, settings, "retail-lead", DEMO_PASSWORD, clock()) is not None
    assert login(store, settings, "retail-lead", "wrong-password-here", clock()) is None
    assert login(store, settings, "nobody", DEMO_PASSWORD, clock()) is None


def test_token_signature_is_checked(settings, clock):
    token = issue_token({"sub": "x", "tenant": "bu-retail", "role": "tenant_admin"}, settings, clock())
    payload, _ = token.split(".")
    forged = f"{payload}.{'0' * 64}"
    with pytest.raises(AuthError, match="signature"):
        verify_token(forged, settings, clock())


def test_malformed_token_is_rejected(settings, clock):
    with pytest.raises(AuthError, match="malformed"):
        verify_token("not-a-token", settings, clock())


def test_expired_token_is_rejected(settings, clock):
    token = issue_token({"sub": "x", "tenant": "bu-retail", "role": "tenant_admin"}, settings, clock())
    clock.now += settings.token_ttl_seconds + 1
    with pytest.raises(AuthError, match="expired"):
        verify_token(token, settings, clock())


def test_agents_are_listed_only_in_their_own_tenant(store):
    assert [a["id"] for a in list_agents(store, "bu-retail")] == ["retail-assistant"]
    assert get_agent(store, "bu-retail", "finance-assistant") is None


def test_document_search_is_scoped_to_the_tenant(store):
    hits = search_documents(store, "bu-finance", "returns policy items")
    assert all(h["id"].startswith("bu-finance") for h in hits)
    assert search_documents(store, "bu-retail", "expense approval limits") == []


def test_add_document_masks_before_storage(store):
    doc = add_document(store, "bu-retail", "Contact", "Write to lead@example.test")
    assert "lead@example.test" not in doc["body"]


def test_quota_allows_requests_up_to_the_limit_then_refuses(store, settings, clock):
    for _ in range(10):  # bu-finance has quota 10 per minute
        check_quota(store, "bu-finance", clock(), settings)
    with pytest.raises(QuotaExceededError) as err:
        check_quota(store, "bu-finance", clock(), settings)
    assert err.value.status == 429 and err.value.retry_after >= 1


def test_quota_is_per_tenant(store, settings, clock):
    for _ in range(10):
        check_quota(store, "bu-finance", clock(), settings)
    assert check_quota(store, "bu-retail", clock(), settings)["remaining"] == 29


def test_cost_report_shows_only_own_tenant_for_tenant_admin(store, settings):
    retail = verify_token(issue_token({"sub": "r", "tenant": "bu-retail", "role": "tenant_admin"}, settings, 1.0), settings, 1.0)
    rows = cost_report(store, retail)
    assert [r["tenant_id"] for r in rows] == ["bu-retail"]


def test_cost_report_refuses_other_tenant_for_tenant_admin(store, settings):
    retail = verify_token(issue_token({"sub": "r", "tenant": "bu-retail", "role": "tenant_admin"}, settings, 1.0), settings, 1.0)
    with pytest.raises(CrossTenantError):
        cost_report(store, retail, "bu-finance")


def test_platform_user_without_role_has_no_cost_access(store, settings):
    anon = verify_token(issue_token({"sub": "p", "tenant": None, "role": "other"}, settings, 1.0), settings, 1.0)
    with pytest.raises(ForbiddenError):
        cost_report(store, anon)


def test_record_usage_updates_tag_ledger(store, settings):
    record_usage(store, settings, "bu-retail", "retail-assistant", 1000)
    rows = cost_report(store, verify_token(issue_token({"sub": "f", "tenant": None, "role": "finance_analyst"}, settings, 1.0), settings, 1.0), "bu-retail")
    assert rows[0]["cost_usd"] == pytest.approx(settings.price_per_1k_tokens_usd)
    assert rows[0]["tag_total_usd"] == rows[0]["cost_usd"]


def test_create_tenant_requires_platform_admin(store, settings):
    tenant_admin = verify_token(issue_token({"sub": "r", "tenant": "bu-retail", "role": "tenant_admin"}, settings, 1.0), settings, 1.0)
    with pytest.raises(ForbiddenError):
        create_tenant(store, tenant_admin, "bu-travel", "Travel", 5, "travel-lead", "Travel-Pass-2026-x", settings)


def test_create_tenant_rejects_bad_id_short_password_and_duplicates(store, settings):
    admin = verify_token(issue_token({"sub": "p", "tenant": None, "role": "platform_admin"}, settings, 1.0), settings, 1.0)
    with pytest.raises(PlatformError):
        create_tenant(store, admin, "Travel!", "Travel", 5, "travel-lead", "Travel-Pass-2026-x", settings)
    with pytest.raises(PlatformError, match="12 characters"):
        create_tenant(store, admin, "bu-travel", "Travel", 5, "travel-lead", "short", settings)
    with pytest.raises(ConflictError):
        create_tenant(store, admin, "bu-retail", "Retail", 5, "other-lead", "Travel-Pass-2026-x", settings)
    with pytest.raises(ConflictError):
        create_tenant(store, admin, "bu-travel", "Travel", 5, "retail-lead", "Travel-Pass-2026-x", settings)


def test_create_agent_is_limited_to_the_callers_tenant(store, settings):
    retail = verify_token(issue_token({"sub": "r", "tenant": "bu-retail", "role": "tenant_admin"}, settings, 1.0), settings, 1.0)
    created = create_agent(store, retail, "returns-helper", "Returns helper")
    assert created["tenant_id"] == "bu-retail"
    assert get_agent(store, "bu-finance", "returns-helper") is None
    with pytest.raises(ConflictError):
        create_agent(store, retail, "returns-helper", "Again")


def test_list_tenants_is_platform_only(store, settings):
    admin = verify_token(issue_token({"sub": "p", "tenant": None, "role": "platform_admin"}, settings, 1.0), settings, 1.0)
    assert {t["id"] for t in list_tenants(store, admin)} == {"bu-retail", "bu-finance", "bu-logistics"}
