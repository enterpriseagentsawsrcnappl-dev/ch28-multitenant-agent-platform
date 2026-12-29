"""Demo data: three synthetic business units, their users, agents and documents. No real data.

Demo passwords are synthetic and exist only for the local stack. They are not credentials.
"""

from __future__ import annotations

from app.store import Store
from app.tools import FINANCE_ANALYST, PLATFORM, PLATFORM_ADMIN, TENANT_ADMIN, add_document, hash_password

DEMO_PASSWORD = "Demo-Pass-2026-local"

TENANTS = [
    {"id": "bu-retail", "name": "Retail", "quota_per_minute": 30},
    {"id": "bu-finance", "name": "Finance Operations", "quota_per_minute": 10},
    {"id": "bu-logistics", "name": "Logistics", "quota_per_minute": 20},
]

USERS = [
    {"username": "platform-admin", "role": PLATFORM_ADMIN, "tenant": None, "groups": ["platform-admins"]},
    {"username": "finance-analyst", "role": FINANCE_ANALYST, "tenant": None, "groups": ["finance-readers"]},
    {"username": "retail-lead", "role": TENANT_ADMIN, "tenant": "bu-retail", "groups": ["bu-retail-users"]},
    {"username": "finance-lead", "role": TENANT_ADMIN, "tenant": "bu-finance", "groups": ["bu-finance-users"]},
    {"username": "logistics-lead", "role": TENANT_ADMIN, "tenant": "bu-logistics", "groups": ["bu-logistics-users"]},
]

AGENTS = [
    {"id": "retail-assistant", "tenant_id": "bu-retail", "name": "Retail policy assistant"},
    {"id": "finance-assistant", "tenant_id": "bu-finance", "name": "Expense policy assistant"},
    {"id": "logistics-assistant", "tenant_id": "bu-logistics", "name": "Dispatch assistant"},
]

DOCUMENTS = [
    {"tenant_id": "bu-retail", "title": "Returns policy",
     "body": "Items can be returned within 30 days with a receipt. Contact returns at returns@example.test for exceptions."},
    {"tenant_id": "bu-retail", "title": "Loyalty points",
     "body": "Members earn one point per dollar spent. Points expire after twelve months of inactivity."},
    {"tenant_id": "bu-finance", "title": "Expense approval limits",
     "body": "Expenses up to 500 need manager approval. Expenses above 500 need a finance business partner."},
    {"tenant_id": "bu-finance", "title": "Month-end close calendar",
     "body": "Close starts on working day one. Journal cut-off is working day three at 17:00."},
    {"tenant_id": "bu-logistics", "title": "Depot dispatch cut-off",
     "body": "Orders placed before 14:00 are dispatched the same day from the north depot. Call +44 20 7946 0000 for urgent loads."},
    {"tenant_id": "bu-logistics", "title": "Carrier onboarding",
     "body": "New carriers need an insurance certificate and two references before their first load is booked."},
]


def seed(store: Store) -> None:
    """Idempotent: does nothing when the platform already has tenants."""
    if store.list("tenant", None):
        return
    for tenant in TENANTS:
        store.put("tenant", {
            "id": tenant["id"], "tenant_id": tenant["id"], "name": tenant["name"],
            "quota_per_minute": tenant["quota_per_minute"], "user_pool_group": f"{tenant['id']}-users",
            "status": "active",
        }, partition=tenant["id"])
    for user in USERS:
        salt = f"salt-{user['username']}"
        store.put("user", {
            "username": user["username"], "role": user["role"], "tenant": user["tenant"], "groups": user["groups"],
            "salt": salt, "pw_hash": hash_password(DEMO_PASSWORD, salt),
        }, partition=user["tenant"] or PLATFORM)
    for agent in AGENTS:
        store.put("agent", {"id": agent["id"], "tenant_id": agent["tenant_id"], "name": agent["name"]},
                  partition=agent["tenant_id"])
    for doc in DOCUMENTS:
        add_document(store, doc["tenant_id"], doc["title"], doc["body"])
