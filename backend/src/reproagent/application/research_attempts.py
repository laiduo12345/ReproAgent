"""Research-scoped retry budget and completed public lookups / validated model outputs."""
from asyncio import sleep
from contextvars import ContextVar
from contextlib import suppress
from reproagent.infrastructure.storage.jobs import LeaseLost
import json
from uuid import uuid4

from reproagent.domain.models import canonical_json_sha256
from reproagent.infrastructure.agent.adapters import TransientModelError
from reproagent.infrastructure.storage.events import EventRepository
from .commands import put, setting


class ResearchInterrupted(RuntimeError):
    pass


attempts = ContextVar("research_attempts", default=None)
DELAYS = (1, 2, 4, 8, 16)


def identity(db, task_id, payload):
    grant = setting(db, "outbound:" + task_id) or {}
    ref = payload["goal_version"]
    row = db.execute("""SELECT confirmation_id FROM confirmations WHERE task_id=? AND goal_id=?
                        AND target_version=? AND target_content_hash=?""",
                     (task_id, ref["object_id"], ref["version"], ref["content_hash"])).fetchone()
    files = setting(db, "goal-inputs:" + row[0]) if row else None
    return canonical_json_sha256([task_id, ref, files, payload.get("conversation"), payload.get("research_feedback"),
                                  payload.get("blocker_research"), grant.get("scope"), grant.get("revision")])


def verified(record, binding):
    return (record and record.get("binding") == binding and
            record.get("digest") == canonical_json_sha256(record.get("entries")))


class ResearchAttempts:
    def __init__(self, jobs, job, path):
        self.jobs, self.job, self.path = jobs, job, path
        self.count = 0
        self.entries = {}
        self.payload = json.loads(job.payload_json)
        self.key = "research-steps:" + job.job_id
        self.failed = False
        with jobs.active_lease(job) as (db, now):
            self.binding = identity(db, job.task_id, self.payload)
            if prior := self.payload.get("resume_from"):
                record = setting(db, "research-steps:" + prior)
                if verified(record, self.binding):
                    self.entries = record["entries"]
            self._save(db, now)

    def _save(self, db, now):
        put(db, self.key, {"binding": self.binding, "entries": self.entries, "retries": self.count,
                            "digest": canonical_json_sha256(self.entries)}, now)

    @property
    def searches(self):
        return sum(k.startswith("search:") for k in self.entries)

    def save(self, key, result):
        with self.jobs.active_lease(self.job) as (db, now):
            if self.binding == identity(db, self.job.task_id, self.payload):
                self.entries[key] = result
                self._save(db, now)

    async def run(self, call):
        while True:
            try:
                return await call()
            except (TransientModelError, ConnectionError, TimeoutError) as error:
                if self.count >= len(DELAYS):
                    self.failed = True
                    raise ResearchInterrupted("研究服务暂时不可用，已用完本轮自动重试。") from error
                delay = max(DELAYS[self.count], getattr(error, "retry_after", 0))
            self.count += 1
            with self.jobs.active_lease(self.job) as (db, now):
                self._save(db, now)
                EventRepository(self.path).append(
                    task_id=self.job.task_id, event_id=uuid4().hex, timestamp=now, type="research.progress",
                    payload=dict(job_id=self.job.job_id, stage="research", kind="round",
                                 summary=f"连接中断，{delay} 秒后重试（{self.count}/5）"), connection=db,
                )
            await sleep(delay)
            with self.jobs.active_lease(self.job) as (db, _):
                if identity(db, self.job.task_id, self.payload) != self.binding:
                    raise ResearchInterrupted("授权或目标已变化，请重新核对。")


class SavedPublicSources:
    """The MCP authorization layer still checks every use, including cache hits."""
    def __init__(self, source, session):
        self.source, self.session = source, session

    async def search(self, query, *, limit, **options):
        return await self._load("search", [query, limit, options], lambda: self.source.search(query, limit=limit, **options))

    async def fetch(self, url, **page):
        return await self._load("fetch", [url, page], lambda: self.source.fetch(url, **page))

    async def _load(self, kind, args, call):
        key = kind + ":" + canonical_json_sha256(args)
        if key in self.session.entries:
            return self.session.entries[key]

        async def retrieve():
            from reproagent.domain.ports import RunnerError
            try:
                return await call()
            except RunnerError as exc:
                if str(exc) in ("All configured community searches failed", "Could not retrieve the public source"):
                    raise ConnectionError("Public lookup interrupted") from exc
                raise

        # A single optional citation must not consume model retries or abort the whole plan.
        if kind == "fetch":
            from reproagent.domain.ports import RunnerError
            try:
                value = await call()
            except (ConnectionError, TimeoutError) as exc:
                raise RunnerError("Could not retrieve the public source") from exc
        else:
            value = await self.session.run(retrieve)
        # A lookup may finish after cancellation. Retain its true audit outcome,
        # while dropping the unauthorized checkpoint.
        with suppress(LeaseLost):
            self.session.save(key, value)
        return value


def public_sources(source):
    session = attempts.get()
    return SavedPublicSources(source, session) if session else source


def model_key(schema, data):
    def stable(value):
        if isinstance(value, dict):
            return {k: stable(v) for k, v in value.items() if k != "retrieved_at"}
        if isinstance(value, (tuple, list)):
            return [stable(v) for v in value]
        return value
    return "model:" + canonical_json_sha256([schema.__name__, stable(data)])
