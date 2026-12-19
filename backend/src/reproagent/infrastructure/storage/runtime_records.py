"""Per-task accounting for Agent records only. References are never charged twice."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import uuid4

from reproagent.domain.models import BudgetUsage
from reproagent.domain.ports import BudgetExceeded
from .budget_ledger import SQLiteBudgetLedger, job_operation
from .jobs import ClaimedJob
from .live_budget import current


@dataclass(frozen=True)
class Account:
    ledger: SQLiteBudgetLedger
    task_id: str
    job: ClaimedJob | None


_current: ContextVar[Account | None] = ContextVar("runtime_records", default=None)


@contextmanager
def recording(path, task_id, job=None):
    token = _current.set(Account(SQLiteBudgetLedger(path), task_id, job))
    try:
        yield
    finally:
        _current.reset(token)


class Record:
    """Reserve exactly for known sizes, or the free balance for a single exclusive command."""
    def __init__(self):
        self.account = _current.get()
        self.ticket = None
        self.limit = None
        self.size = 0
        self.interrupted = False

    async def start(self, length=None):
        if not (account := self.account) or self.ticket:
            return
        job = account.job
        if length is None:
            length = max(1, account.ledger.read(account.task_id).remaining.record_bytes)
        key = "record:" + uuid4().hex
        self.ticket = await account.ledger.reserve(
            task_id=account.task_id, run_id=job.run_id if job else None, job=job,
            operation_id=job_operation(job, key) if job else key, estimate=BudgetUsage(record_bytes=length),
        )
        self.limit = length

    async def ensure(self, additional):
        await self.start()
        if self.limit is not None and current.get() and self.size + additional > self.limit:
            ledger, task = self.account.ledger, self.account.task_id
            await ledger.ensure(task, "record_bytes", self.size + additional - self.limit)
            extra = ledger.read(task).remaining.record_bytes
            ledger.grow(task, self.ticket, "record_bytes", extra)
            self.limit += extra

    async def write(self, stream, data):
        await self.ensure(len(data))
        available = len(data) if self.limit is None else self.limit - self.size
        self.size += stream.write(data[:available])
        if len(data) > available:
            self.interrupted = True
            raise BudgetExceeded("record_bytes")

    async def finish(self, saved):
        if self.ticket:
            await self.account.ledger.settle(
                self.ticket, BudgetUsage(record_bytes=self.size if saved else 0),
                records_exhausted=self.interrupted,
            )
            self.ticket = None
