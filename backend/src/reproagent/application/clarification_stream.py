"""Live clarification output belongs to the API lifespan, not a request or an SSE connection."""

import asyncio
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import uuid4

from reproagent.domain.models import TaskMessage


@dataclass
class Turn:
    task_id: str
    turn_id: str
    revision: int
    reply_id: str = field(default_factory=lambda: uuid4().hex)
    retry_of: str | None = None
    text: str = ""
    reasoning: str = ""
    stage: str = "正在整理输入"
    steps: list[str] = field(default_factory=lambda: ["正在整理输入"])
    seq: int = 0
    job: asyncio.Task | None = None

    def frame(self, kind="snapshot", **data):
        frame = dict(task_id=self.task_id, turn_id=self.turn_id, reply_id=self.reply_id,
                     revision=self.revision, seq=self.seq, kind=kind, retry_of=self.retry_of, **data)
        if kind == "snapshot":
            frame.update(text=self.text, reasoning=self.reasoning, stage=self.stage, steps=list(self.steps))
        return frame


class ClarificationStream:
    def __init__(self):
        self.active: dict[str, Turn] = {}
        self.jobs: set[asyncio.Task] = set()
        self.listeners: dict[str, set[asyncio.Queue]] = defaultdict(set)

    @contextmanager
    def subscribe(self, task_id: str):
        queue = asyncio.Queue(maxsize=128)
        listeners = self.listeners[task_id]
        listeners.add(queue)
        if turn := self.active.get(task_id):
            queue.put_nowait(turn.frame())
        else:
            queue.put_nowait(dict(kind="idle", task_id=task_id))
        try:
            yield queue
        finally:
            listeners.remove(queue)
            if not listeners:
                del self.listeners[task_id]

    def _publish(self, turn: Turn, frame: dict):
        for queue in self.listeners.get(turn.task_id, ()):
            if queue.full():
                # Replace a slow subscriber's backlog with an equivalent current snapshot.
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(frame if frame["kind"] == "end" else turn.frame())
            else:
                queue.put_nowait(frame)

    def start(self, turn: Turn, work):
        self.active[turn.task_id] = turn
        self._publish(turn, turn.frame())
        turn.job = asyncio.create_task(work, name=f"clarify-{turn.turn_id}")
        self.jobs.add(turn.job)
        turn.job.add_done_callback(self.jobs.discard)

    def emit(self, turn: Turn, kind: str, value: str):
        if self.active.get(turn.task_id) is not turn:
            return
        if kind in ("replace_text", "replace_reasoning"):
            if kind == "replace_text":
                turn.text = value
            else:
                turn.reasoning = value[:32000]
            turn.seq += 1
            self._publish(turn, turn.frame())
            return
        if not value:
            return
        if kind == "text":
            turn.text += value
        elif kind == "reasoning":
            value = value[:max(0, 32000 - len(turn.reasoning))]
            if not value:
                return
            turn.reasoning += value
        elif kind == "stage":
            turn.stage = value
            turn.steps.append(value)
        else:
            return
        turn.seq += 1
        self._publish(turn, turn.frame(kind, value=value))

    def finish(self, turn: Turn, status: str, reply: TaskMessage | None, *, goal_version: dict | None = None):
        if self.active.get(turn.task_id) is not turn:
            return
        del self.active[turn.task_id]
        if turn.job and turn.job is not asyncio.current_task():
            turn.job.cancel()
        turn.seq += 1
        self._publish(turn, turn.frame("end", status=status, goal_version=goal_version,
                                       reply=reply.model_dump(mode="json") if reply else None))

    async def close(self):
        for job in self.jobs:
            if not job.cancelling():
                job.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
