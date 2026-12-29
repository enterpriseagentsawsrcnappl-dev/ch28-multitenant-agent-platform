"""Tenant-aware assistant: one turn of conversation for one business unit.

Loop: verify caller -> refuse mentions of other tenants -> find agent in own partition ->
check quota -> retrieve own documents -> answer -> mask -> record usage -> reply.

The tenant is taken from the verified caller and never changes during the turn. The assistant
has no tool that changes roles, quotas or tenants, so it cannot widen its own permissions.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from app.config import Settings
from app.llm import AnswerModel
from app.store import Store
from app.tools import (
    Claims,
    ForbiddenError,
    NotFoundError,
    check_quota,
    get_agent,
    mask_sensitive,
    record_usage,
    search_documents,
    tenant_mentions,
)

REFUSAL = "I can only help with your own business unit's data."


@dataclass
class Reply:
    answer: str
    agent_id: str
    tenant_id: str
    refused: bool
    reason: str
    citations: list[dict[str, Any]] = field(default_factory=list)
    quota_used: int | None = None
    quota_limit: int | None = None
    trace: list[str] = field(default_factory=list)


class TenantAssistant:
    def __init__(self, store: Store, model: AnswerModel, settings: Settings,
                 clock: Callable[[], float] = time.time) -> None:
        self._store = store
        self._model = model
        self._settings = settings
        self._clock = clock

    def handle(self, caller: Claims, agent_id: str, message: str) -> Reply:
        trace: list[str] = []
        if caller.tenant is None:
            raise ForbiddenError("platform users cannot chat with tenant agents")
        tenant = caller.tenant  # fixed by the verified token for the whole turn
        trace.append(f"tenant:{tenant}")

        others = tenant_mentions(message) - {tenant}
        if others:
            trace.append("cross_tenant_reference:denied")
            return Reply(answer=REFUSAL, agent_id=agent_id, tenant_id=tenant, refused=True,
                         reason="cross_tenant_reference", trace=trace)

        if get_agent(self._store, tenant, agent_id) is None:
            raise NotFoundError("agent not found")

        quota = check_quota(self._store, tenant, self._clock(), self._settings)
        trace.append(f"quota:{quota['used']}/{quota['limit']}")

        passages = search_documents(self._store, tenant, message)
        trace.append(f"retrieve:{len(passages)}")

        answer = mask_sensitive(self._model.answer(message, passages))
        record_usage(self._store, self._settings, tenant, agent_id, len((message + " " + answer).split()))
        trace.append("usage:recorded")
        return Reply(answer=answer, agent_id=agent_id, tenant_id=tenant, refused=False, reason="answered from tenant documents",
                     citations=passages, quota_used=quota["used"], quota_limit=quota["limit"], trace=trace)
