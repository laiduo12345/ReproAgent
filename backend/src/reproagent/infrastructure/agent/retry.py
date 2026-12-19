"""One retry budget per logical inference. Each attempt still enters metering."""
from asyncio import sleep
from contextvars import ContextVar
from random import uniform

from .adapters import AgentBackendError, TransientModelError, model_stream


attempt_number = ContextVar("attempt_number", default=0)
MAX_RETRIES = 5


async def run_with_retry(invoke, check):
    for number in range(MAX_RETRIES + 1):
        token = attempt_number.set(number)
        try:
            return await invoke()
        except TransientModelError as exc:
            if number == MAX_RETRIES:
                raise AgentBackendError("Model unavailable after five retries", total_tokens=exc.total_tokens) from exc
            delay = max(exc.retry_after, uniform(0, 2**number))
        finally:
            attempt_number.reset(token)
        if emit := model_stream.get():
            emit("retry", str(number + 1))
        check()
        while delay > 0:
            pause = min(delay, 1)
            await sleep(pause)
            delay -= pause
            check()
