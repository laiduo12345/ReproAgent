"""A budget gate belongs to one live execution or clarification, never to a replacement job."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from time import monotonic

from reproagent.domain.ports import ApprovalUnavailable


current = ContextVar("live_budget", default=None)


class LiveBudget:
    def __init__(self, approve):
        self.approve = approve
        self.lock = asyncio.Lock()
        self.paused = None
        self.waited = 0.0
        self.timers = {}
        self.grants = {}
        self.sandbox = None
        self.closed = False

    def clock(self):
        return (self.paused if self.paused is not None else monotonic()) - self.waited

    async def ready(self):
        async with self.lock:
            if self.closed:
                raise ApprovalUnavailable("Budget was declined or the active job ended.")

    async def extend(self, dimension, previous, minimum, ceiling=2**53 - 1):
        async with self.lock:
            if self.closed:
                raise ApprovalUnavailable("This budget request is no longer active.")
            if self.grants.get(dimension, -1) >= minimum and dimension != "research_steps":
                return self.grants[dimension]
            if minimum > ceiling:
                raise ApprovalUnavailable("The requested amount exceeds the supported resource limit.")
            proposal = min(ceiling, max(minimum, previous * 2, 1))
            self.paused = monotonic()
            for timer in list(self.timers):
                if not timer.expired():
                    timer.reschedule(None)
            try:
                if self.sandbox:
                    await self.sandbox.pause_for_budget()
                await self.approve(dimension, previous, proposal)
                self.grants[dimension] = proposal
            except BaseException:
                self.closed = True
                raise
            finally:
                elapsed = monotonic() - self.paused
                self.paused = None
                self.waited += elapsed
                for timer, end in list(self.timers.items()):
                    if not timer.expired():
                        timer.reschedule(asyncio.get_running_loop().time() + max(0, end - self.clock()))
                if self.sandbox:
                    await self.sandbox.resume_after_budget(int(elapsed * 1000), self.closed)
            return proposal


@contextmanager
def live_session(approve):
    token = current.set(LiveBudget(approve))
    try:
        yield current.get()
    finally:
        current.reset(token)


@asynccontextmanager
async def active_timeout(seconds):
    """An approval can arrive while a subprocess or transfer is still in flight."""
    gate = current.get()
    async with asyncio.timeout(None if gate and gate.paused is not None else seconds) as timer:
        if gate and seconds is not None:
            gate.timers[timer] = gate.clock() + seconds
        try:
            yield timer
        finally:
            if gate:
                gate.timers.pop(timer, None)


def clock():
    gate = current.get()
    return gate.clock() if gate else monotonic()
