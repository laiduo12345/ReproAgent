"""Meter real model and retrieval operations. Never persist prompts or provider bodies."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from itertools import count
import json
from os import getenv
from time import perf_counter_ns
from uuid import uuid4

from reproagent.domain.models import BudgetUsage
from reproagent.domain.ports import BudgetExceeded
from reproagent.infrastructure.storage.budget_ledger import SQLiteBudgetLedger, job_operation
from reproagent.infrastructure.storage.jobs import ClaimedJob

from .retry import run_with_retry
from .adapters import AgentBackendError, AgentTurn, JSON, chat_payload
from reproagent.domain.models import ContextPolicy
from .outbound import grant_record, OutboundDenied, RequestLimitExceeded, TaskModel, TaskSearch


def _tokens(text: str) -> int:
    return (len(text.encode()) + 3) // 4


@dataclass(frozen=True)
class MeteredModel:
    model: TaskModel
    job: ClaimedJob | None = None
    _sequence: count = field(default_factory=lambda: count(1), repr=False, compare=False)
    info: dict | None = None
    context_policy: ContextPolicy | None = None

    def can_summarize(self):
        from contextlib import closing
        from reproagent.infrastructure.storage.database import connect
        with closing(connect(self.model.policy.database)) as db:
            grant = grant_record(db, self.model.task_id)
            return bool(grant and grant["used"] + 1 < grant["limit"])

    @property
    def supports_tools(self):
        from .adapters import ModelAdapter
        return isinstance(self.model.backend, ModelAdapter)

    async def run(self, prompt: str) -> AgentTurn:
        return await self._measure(_tokens(prompt), lambda: self.model.run(prompt))

    async def complete(
        self, messages: Sequence[JSON], *, tools: Sequence[JSON] = (), tool_choice: str | JSON | None = None,
    ) -> AgentTurn:
        payload = chat_payload(messages, tools, tool_choice)
        return await self._measure(
            _tokens(json.dumps(payload, ensure_ascii=False)),
            lambda: self.model.complete(messages, tools=tools, tool_choice=tool_choice),
        )

    async def _measure(self, input_tokens: int, invoke: Callable[[], Awaitable[AgentTurn]]) -> AgentTurn:
        def check():
            if self.job:
                from reproagent.infrastructure.storage.jobs import JobRepository
                with JobRepository(self.model.policy.database).active_lease(self.job) as (db, _):
                    self.model.policy.check_current(db, self.job.task_id)

        return await run_with_retry(lambda: self._attempt(input_tokens, invoke), check)

    async def _attempt(self, input_tokens: int, invoke: Callable[[], Awaitable[AgentTurn]]) -> AgentTurn:
        ledger = SQLiteBudgetLedger(self.model.policy.database)
        rate = getenv("REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS")
        price = int(rate) if rate and rate.isdecimal() else None

        if self.info:
            price = self.info["rate"]
        reported = None
        details = {}

        def usage(tokens):
            return BudgetUsage(tokens=tokens, cost_usd_micros=(tokens * (price or 0) + 999) // 1000)

        estimate = input_tokens + 1
        operation = job_operation(self.job, f"model:{next(self._sequence)}") if self.job else "model:" + uuid4().hex
        try:
            reservation = await ledger.reserve(
                task_id=self.model.task_id, run_id=self.job.run_id if self.job else None, job=self.job,
                operation_id=operation, estimate=usage(estimate), category="model",
                cost_known=price is not None, model_info=self.info,
            )
        except BudgetExceeded as error:
            if self.job:
                raise
            raise OutboundDenied("澄清预算不足或缺少费用估价，请核对任务预算和宿主费率。") from error
        started = perf_counter_ns()
        tokens, fallback = None, estimate
        denied = False
        interrupted = False
        try:
            turn = await invoke()
            reported = turn.reported_model
            details = {name: value for name in (
                "prompt_tokens", "cached_prompt_tokens", "completion_tokens", "reasoning_tokens"
            ) if (value := getattr(turn, name)) is not None}
            tokens = turn.total_tokens
            if tokens is None and turn.prompt_tokens is not None and turn.completion_tokens is not None:
                tokens = turn.prompt_tokens + turn.completion_tokens
            if tokens is None:
                fallback = turn.prompt_tokens if turn.prompt_tokens is not None else input_tokens
                fallback += (turn.completion_tokens if turn.completion_tokens is not None
                             else _tokens(turn.text or "") + _tokens(turn.reasoning or ""))
                if turn.tool_calls and turn.completion_tokens is None:
                    fallback += _tokens(json.dumps([dict(call) for call in turn.tool_calls], ensure_ascii=False))
            return turn
        except AgentBackendError as error:
            tokens = error.total_tokens
            interrupted = error.partial_usage
            raise
        except asyncio.CancelledError as error:
            tokens = getattr(error, "model_total_tokens", None)
            interrupted = True
            raise
        except OutboundDenied:
            denied = True
            tokens = 0
            raise
        finally:
            basis = []
            if tokens is None:
                basis.append("按 UTF-8 每 4 字节约 1 Token 估算，失败时沿用预留")
            elif interrupted:
                basis.append("回合中断，仅包含中断前最后一次上报的累计 Token")
            if price is not None and not denied:
                source = "模型估算费率" if self.info and not self.info["host_rate"] else "宿主费率"
                basis.append(f"{source} {Decimal(price) / 1000} 美元/百万 Token")
            await ledger.settle(reservation, usage(fallback if tokens is None else tokens),
                                elapsed_ms=(perf_counter_ns() - started) // 1_000_000,
                                estimate_basis="；".join(basis) or None, cost_known=True if denied else None,
                                reported_model=reported, token_details=details)


@dataclass(frozen=True)
class MeteredSearch:
    source: TaskSearch
    job: ClaimedJob
    _sequence: count = field(default_factory=lambda: count(1), init=False, repr=False, compare=False)

    async def search(self, query: str, *, limit: int, **options):
        return await self._measure(True, lambda: self.source.search(query, limit=limit, **options))

    async def fetch(self, url: str, **page):
        return await self._measure(False, lambda: self.source.fetch(url, **page))

    async def _measure(self, search, call):
        ledger = SQLiteBudgetLedger(self.source.policy.database)
        usage = BudgetUsage(search_rounds=int(search))
        reservation = await ledger.reserve(
            task_id=self.job.task_id, run_id=self.job.run_id, job=self.job,
            operation_id=job_operation(self.job, f"retrieval:{next(self._sequence)}"),
            estimate=usage, category="search",
        )
        start = perf_counter_ns()
        try:
            return await call()
        except OutboundDenied as error:
            usage = BudgetUsage()
            if isinstance(error, RequestLimitExceeded):
                # MCP may mask the exception. Retire the lease before returning to the tool.
                ledger.stop_requests(self.job, error.minimum)
                raise BudgetExceeded("requests") from error
            raise
        finally:
            await ledger.settle(reservation, usage, elapsed_ms=(perf_counter_ns() - start) // 1_000_000)
