"""Tenant-scoped tools. Plain Python; the only place domain side effects happen.

The REST API and the MCP server both call these functions. The tenant always comes from the
verified token (`Claims`), never from a request body or from model output. Store reads are
partitioned by tenant ID, so another tenant's records are simply not found.

Local stand-ins for AWS services:
  Cognito user pool  -> `user` records, password hashes, HMAC-signed tokens (login, verify_token)
  DynamoDB partitions -> store partitions keyed by tenant ID
  API Gateway quotas -> `request` events counted in a sliding window (check_quota)
  Cost Explorer tags -> `usage` events plus a `tag_total` ledger keyed by cost tag (cost_report)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import dataclass
from typing import Any

from app.config import Settings
from app.store import Store

PLATFORM = "platform"
PLATFORM_ADMIN = "platform_admin"
TENANT_ADMIN = "tenant_admin"
FINANCE_ANALYST = "finance_analyst"
PBKDF2_ROUNDS = 50_000

TENANT_ID_RE = re.compile(r"^bu-[a-z0-9-]{2,30}$")
TENANT_MENTION_RE = re.compile(r"\bbu-[a-z0-9-]{2,30}\b")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_RE = re.compile(r"\+?\d[\d -]{8,14}\d")
CARD_RE = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")


class PlatformError(Exception):
    """Base error. The API maps `status` and `code` to the {code, message} envelope."""

    status = 400
    code = "invalid_request"

    def __init__(self, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.retry_after = retry_after


class AuthError(PlatformError):
    status = 401
    code = "unauthenticated"


class ForbiddenError(PlatformError):
    status = 403
    code = "forbidden"


class CrossTenantError(PlatformError):
    status = 403
    code = "cross_tenant"


class NotFoundError(PlatformError):
    status = 404
    code = "not_found"


class ConflictError(PlatformError):
    status = 409
    code = "conflict"


class QuotaExceededError(PlatformError):
    status = 429
    code = "quota_exceeded"


@dataclass(frozen=True)
class Claims:
    """The verified caller. `tenant` is None for platform-level users."""

    sub: str
    tenant: str | None
    role: str
    exp: int


def mask_sensitive(text: str) -> str:
    """Mask emails, phone numbers and card-like numbers before any reply or stored text."""
    text = EMAIL_RE.sub("[email]", text)
    text = CARD_RE.sub(lambda m: "**** **** **** " + re.sub(r"\D", "", m.group(0))[-4:], text)
    return PHONE_RE.sub("[phone]", text)


def tenant_mentions(text: str) -> set[str]:
    return set(TENANT_MENTION_RE.findall(text.lower()))


def require_role(caller: Claims, *roles: str) -> None:
    if caller.role not in roles:
        raise ForbiddenError(f"role {caller.role} may not perform this action")


# ---------- identity (Cognito stand-in) ----------

def hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), PBKDF2_ROUNDS).hex()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(payload: str, settings: Settings) -> str:
    return hmac.new(settings.token_signing_key.encode(), payload.encode(), hashlib.sha256).hexdigest()


def issue_token(claims: dict[str, Any], settings: Settings, now: float) -> str:
    body = {**claims, "exp": int(now) + settings.token_ttl_seconds}
    payload = _b64(json.dumps(body, sort_keys=True).encode())
    return f"{payload}.{_sign(payload, settings)}"


def verify_token(token: str, settings: Settings, now: float) -> Claims:
    try:
        payload, signature = token.split(".")
    except ValueError as exc:
        raise AuthError("malformed token") from exc
    if not hmac.compare_digest(signature, _sign(payload, settings)):
        raise AuthError("invalid token signature")
    try:
        body = json.loads(_unb64(payload))
        claims = Claims(sub=body["sub"], tenant=body.get("tenant"), role=body["role"], exp=int(body["exp"]))
    except (ValueError, KeyError, TypeError) as exc:
        raise AuthError("malformed token") from exc
    if claims.exp <= now:
        raise AuthError("token expired")
    return claims


def login(store: Store, settings: Settings, username: str, password: str, now: float) -> str | None:
    user = next((u for u in store.list("user", None) if u["username"] == username), None)
    if user is None:
        return None
    if not hmac.compare_digest(hash_password(password, user["salt"]), user["pw_hash"]):
        return None
    return issue_token({"sub": user["username"], "tenant": user["tenant"], "role": user["role"]}, settings, now)


# ---------- tenants ----------

def get_tenant(store: Store, tenant_id: str) -> dict[str, Any] | None:
    return store.get("tenant", tenant_id, tenant_id)


def create_tenant(store: Store, caller: Claims, tenant_id: str, name: str, quota_per_minute: int,
                  admin_username: str, admin_password: str, settings: Settings) -> dict[str, Any]:
    """Platform admin creates a tenant: its user-pool group, its quota and its first admin user.

    Nothing here is specific to one tenant, so adding a tenant is a data write, not a code change.
    """
    require_role(caller, PLATFORM_ADMIN)
    if not TENANT_ID_RE.match(tenant_id):
        raise PlatformError("tenant_id must look like bu-<name>", None)
    if get_tenant(store, tenant_id) is not None:
        raise ConflictError("tenant already exists")
    if len(admin_password) < 12:
        raise PlatformError("admin password must be at least 12 characters")
    if any(u["username"] == admin_username for u in store.list("user", None)):
        raise ConflictError("username already exists")
    group = f"{tenant_id}-users"
    tenant = store.put("tenant", {
        "id": tenant_id, "tenant_id": tenant_id, "name": name, "quota_per_minute": quota_per_minute,
        "user_pool_group": group, "status": "active",
    }, partition=tenant_id)
    salt = f"salt-{admin_username}"
    store.put("user", {
        "username": admin_username, "role": TENANT_ADMIN, "tenant": tenant_id, "groups": [group],
        "salt": salt, "pw_hash": hash_password(admin_password, salt),
    }, partition=tenant_id)
    return tenant


def list_tenants(store: Store, caller: Claims) -> list[dict[str, Any]]:
    require_role(caller, PLATFORM_ADMIN)
    return store.list("tenant", None)


def check_quota(store: Store, tenant_id: str, now: float, settings: Settings) -> dict[str, int]:
    """Counts requests in a sliding window. Raises QuotaExceededError when the tenant is at its quota."""
    tenant = get_tenant(store, tenant_id)
    if tenant is None:
        raise NotFoundError("tenant not found")
    limit = int(tenant["quota_per_minute"])
    window_start = now - settings.quota_window_seconds
    recent = [e["ts"] for e in store.list("request", tenant_id) if e["ts"] > window_start]
    if len(recent) >= limit:
        retry = int(min(recent) + settings.quota_window_seconds - now) + 1
        raise QuotaExceededError(f"tenant quota of {limit} requests per minute is exceeded", retry_after=retry)
    store.put("request", {"ts": now}, partition=tenant_id)
    return {"limit": limit, "used": len(recent) + 1, "remaining": limit - len(recent) - 1}


def quota_status(store: Store, tenant_id: str, now: float, settings: Settings) -> dict[str, int]:
    tenant = get_tenant(store, tenant_id)
    if tenant is None:
        raise NotFoundError("tenant not found")
    window_start = now - settings.quota_window_seconds
    used = len([e for e in store.list("request", tenant_id) if e["ts"] > window_start])
    return {"limit": int(tenant["quota_per_minute"]), "used": used, "window_seconds": settings.quota_window_seconds}


# ---------- agents and documents (tenant partitions) ----------

def list_agents(store: Store, tenant_id: str) -> list[dict[str, Any]]:
    return store.list("agent", tenant_id)


def get_agent(store: Store, tenant_id: str, agent_id: str) -> dict[str, Any] | None:
    return store.get("agent", agent_id, tenant_id)


def create_agent(store: Store, caller: Claims, agent_id: str, name: str) -> dict[str, Any]:
    """Tenant admin adds an assistant agent to their own tenant partition."""
    require_role(caller, TENANT_ADMIN)
    if not re.match(r"^[a-z0-9-]{3,40}$", agent_id):
        raise PlatformError("agent id must be 3-40 lowercase letters, digits or dashes")
    if get_agent(store, caller.tenant, agent_id) is not None:
        raise ConflictError("agent already exists")
    return store.put("agent", {"id": agent_id, "tenant_id": caller.tenant, "name": name}, partition=caller.tenant)


def add_document(store: Store, tenant_id: str, title: str, body: str) -> dict[str, Any]:
    doc_id = f"{tenant_id}-doc-{len(store.list('document', tenant_id)) + 1}"
    return store.put("document", {
        "id": doc_id, "tenant_id": tenant_id, "title": mask_sensitive(title)[:120], "body": mask_sensitive(body)[:2000],
    }, partition=tenant_id)


def search_documents(store: Store, tenant_id: str, query: str, limit: int = 3) -> list[dict[str, Any]]:
    words = {w for w in re.findall(r"[a-z]+", query.lower()) if len(w) > 2}
    scored = []
    for doc in store.list("document", tenant_id):
        haystack = set(re.findall(r"[a-z]+", (doc["title"] + " " + doc["body"]).lower()))
        score = len(words & haystack)
        if score:
            scored.append((score, doc))
    scored.sort(key=lambda s: (-s[0], s[1]["id"]))
    return [{"id": d["id"], "title": d["title"], "body": d["body"]} for _, d in scored[:limit]]


# ---------- usage and cost ----------

def record_usage(store: Store, settings: Settings, tenant_id: str, agent_id: str, tokens: int) -> dict[str, Any]:
    cost = round(tokens / 1000 * settings.price_per_1k_tokens_usd, 6)
    tag = f"{tenant_id}/{agent_id}"
    usage = store.put("usage", {"tag": tag, "agent_id": agent_id, "tokens": tokens, "cost_usd": cost}, partition=tenant_id)
    ledger = store.get("tag_total", tag, tenant_id) or {"id": tag, "tag": tag, "cost_usd": 0.0}
    ledger["cost_usd"] = round(ledger["cost_usd"] + cost, 6)
    store.put("tag_total", ledger, partition=tenant_id)
    return usage


def cost_report(store: Store, caller: Claims, tenant_id: str | None = None) -> list[dict[str, Any]]:
    """Cost by tenant. Finance analysts and platform admins see all tenants; tenant admins see their own."""
    if caller.role in (FINANCE_ANALYST, PLATFORM_ADMIN):
        tenants = [tenant_id] if tenant_id else [t["id"] for t in store.list("tenant", None)]
    elif caller.tenant is not None:
        if tenant_id and tenant_id != caller.tenant:
            raise CrossTenantError("that tenant is not yours")
        tenants = [caller.tenant]
    else:
        raise ForbiddenError("no cost access for this role")
    rows = []
    for tid in tenants:
        if get_tenant(store, tid) is None:
            raise NotFoundError("tenant not found")
        usage_total = round(sum(u["cost_usd"] for u in store.list("usage", tid)), 6)
        tag_total = round(sum(t["cost_usd"] for t in store.list("tag_total", tid)), 6)
        rows.append({
            "tenant_id": tid,
            "requests": len(store.list("usage", tid)),
            "cost_usd": usage_total,
            "tag_total_usd": tag_total,
            "within_1_percent": abs(usage_total - tag_total) <= 0.01 * max(abs(tag_total), 1e-9),
        })
    return rows
