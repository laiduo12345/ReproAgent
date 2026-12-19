"""Resolve a model once per turn. Concurrent attempts never share mutable clients."""

from collections.abc import Sequence
from contextlib import closing
from contextvars import ContextVar
from dataclasses import replace
from itertools import count

from reproagent.infrastructure.storage.budget_ledger import SQLiteBudgetLedger
from reproagent.infrastructure.storage.database import connect

from .adapters import AgentTurn, JSON, TurnBackend
from .catalog import Directory, Unavailable
from .metering import MeteredModel
from .outbound import reserve_live, OutboundDenied, OutboundPolicy, RequestLimitExceeded, TaskModel, grant_record
from .runtime import RuntimeConfigurationError


def configured_for_tools(db, task_id, role):
    """Inspect the frozen provider without resolving credentials while archiving a run."""
    record = grant_record(db, task_id) or {}
    binding = record.get("bindings", {}).get(role)
    if not binding:
        return False
    try:
        provider, _ = Directory.load(db).catalog.find(binding["model_id"])
    except Unavailable:
        return False
    return provider.kind == "openai-compatible"


def bind_turn(path, task_id, role, factory, job=None, sequence=None, *, policy=None):
    with closing(connect(path)) as db:
        db.execute("BEGIN")
        if policy is None:
            policy = OutboundPolicy.lookup(path, task_id, db=db)
        else:
            policy = replace(policy, pinned_role=role)
        policy.check_current(db, task_id)
        directory = Directory.load(db)
        binding = policy.bindings[role]
        info = directory.billing(role, binding, policy.selection_revision)
    try:
        config = directory.settings(role, binding).resolved()
        backend = factory(role, config=config)
    except RuntimeConfigurationError:
        raise OutboundDenied("无法启动模型客户端。请检查模型配置和凭据。") from None
    model = TaskModel(backend, replace(policy, pinned_role=role), task_id)
    return MeteredModel(model, job, sequence or count(1), info, directory.catalog.find(binding.model_id)[1].context)


class JobTurns(TurnBackend):
    def __init__(self, path, job, role, factory):
        self.path, self.job, self.role, self.factory = path, job, role, factory
        self.sequence = count(1)
        self.current = ContextVar(f"model:{role}")

    def begin_turn(self):
        if current := self.current.get(None):
            with closing(connect(self.path)) as db:
                db.execute("BEGIN")
                grant = grant_record(db, self.job.task_id)
                policy = current.model.policy
                if grant and grant["scope"] == policy.scope and grant.get("revision", 1) == policy.selection_revision:
                    policy.check_current(db, self.job.task_id)
                    return
        self.current.set(bind_turn(self.path, self.job.task_id, self.role, self.factory, self.job, self.sequence))

    @property
    def supports_tools(self):
        if model := self.current.get(None):
            return model.supports_tools
        with closing(connect(self.path)) as db:
            return configured_for_tools(db, self.job.task_id, self.role)

    @property
    def context_policy(self):
        return self.current.get().context_policy

    def can_summarize(self):
        return self.current.get().can_summarize()

    async def admit_continuation(self):
        ledger = SQLiteBudgetLedger(self.path)
        for key in ("tokens", "cost_usd_micros"):
            await ledger.ensure(self.job.task_id, key)
        await reserve_live(self, self.job.task_id, 0, leave_for_model=True)

    def check_continuation(self) -> None:
        SQLiteBudgetLedger(self.path).require_model_budget(self.job)
        with closing(connect(self.path)) as db:
            db.execute("BEGIN")
            self.check_current(db, self.job.task_id)
            grant = grant_record(db, self.job.task_id)
            if grant["used"] >= grant["limit"]:
                raise RequestLimitExceeded(grant["used"] + 1)

    async def run(self, prompt):
        return await self.current.get().run(prompt)

    async def complete(
        self, messages: Sequence[JSON], *, tools: Sequence[JSON] = (), tool_choice: str | JSON | None = None,
    ) -> AgentTurn:
        return await self.current.get().complete(messages, tools=tools, tool_choice=tool_choice)

    def check_current(self, db, task_id):
        self.current.get().model.policy.check_current(db, task_id)

    def reserve(self, task_id, *args, **kwargs):
        # MCP tool dispatch may run in a sibling task. Retrieval has the same scope across model choices.
        OutboundPolicy.lookup(self.path, task_id).reserve(task_id, *args, **kwargs)

    @property
    def database(self):
        return self.path
