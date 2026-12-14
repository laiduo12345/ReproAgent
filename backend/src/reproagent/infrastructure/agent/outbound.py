"""One explicit grant and an atomic request ceiling for each real task."""

from contextlib import closing
from dataclasses import dataclass, replace
import json
from os import getenv
from pathlib import Path
from sqlite3 import Connection
from time import perf_counter_ns, time_ns

from reproagent.domain.models import canonical_json_sha256
from reproagent.domain.ports import RunnerError
from reproagent.infrastructure.search.public import CommunityResearch
from reproagent.infrastructure.storage.database import connect

from .adapters import AgentBackendAdapter, AgentBackendError, AgentTurn
from .runtime import RuntimeConfigurationError
from .settings import RoleSettings, runtime_roles


# Fence stale in-flight clients, including a credential-only rotation.
_CURRENT = """
    COALESCE((SELECT json_extract(value_json, '$.revision') FROM settings WHERE key='model:research'), 1) = ?
    AND COALESCE((SELECT json_extract(value_json, '$.revision') FROM settings WHERE key='model:execution'), 1) = ?
"""


def check_task_scope(database: Path, task_id: str, expected: str | None) -> None:
    # A different API process must never add offline content to an authorized task.
    with closing(connect(database)) as db:
        row = db.execute("SELECT json_extract(value_json, '$.scope') FROM settings WHERE key = ?",
                         ("outbound:" + task_id,)).fetchone()
    if (row[0] if row else None) != expected:
        raise OutboundDenied("任务的外发授权与当前运行配置不一致，请使用原配置打开任务。")


class OutboundDenied(RunnerError):
    """The task has no matching consent or no remaining request allowance."""


@dataclass(frozen=True)
class OutboundPolicy:
    database: Path
    scope: str
    notice: str
    limit: int
    revisions: tuple[int, int] = (1, 1)

    @classmethod
    def configured(cls, database: Path, roles: tuple[RoleSettings, RoleSettings] | None = None) -> "OutboundPolicy":
        # Called after model_backend() has validated the adapter configuration.
        try:
            limit = int(getenv("REPROAGENT_REQUEST_LIMIT", ""))
            if not 1 <= limit <= 2**31 - 1:
                raise ValueError
        except ValueError:
            raise RuntimeConfigurationError("Set a positive per-task REPROAGENT_REQUEST_LIMIT.") from None
        kind = getenv("REPROAGENT_MODEL_BACKEND", "").strip()
        base = getenv("REPROAGENT_MODEL_BASE_URL", "").strip().rstrip("/")
        model = getenv("REPROAGENT_MODEL", "").strip()
        executable = getenv("REPROAGENT_CODEX_EXECUTABLE")
        legacy_scope = (kind, "", model, executable or None) if kind == "codex" else (kind, base, model, None)
        roles = roles or runtime_roles(database)
        research, execution = (role.config for role in roles)
        if research.public_scope == execution.public_scope == legacy_scope:
            destination = research.destination
            model_scope = [kind, base, model, executable]
            data_notice = f"本任务将向 {destination} 发送对话、附件片段、公开资料和可写文件片段，用于澄清、研究与修复。"
        else:
            model_scope = [{"research": research.public_scope, "execution": execution.public_scope}]
            data_notice = (
                f"本任务将向 {research.destination} 发送澄清与研究所需的对话、附件片段和公开资料，"
                f"向 {execution.destination} 发送执行修复所需的候选方案、可写文件片段和检查输出。"
            )
        notice = (
            data_notice
            + "公开讨论链接和目标检索词可能发送给 GitHub 和 Stack Overflow，"
            "并可能读取 Python、pandas、NumPy 和 OpenCV 的官方文档。"
            f"本任务最多使用 {limit} 次模型调用或资料请求，失败和重试也计数。"
            "该额度仅统计请求次数。是否允许本任务按以上范围发送数据？"
        )
        scope = canonical_json_sha256([notice, *model_scope])
        return cls(database, scope, notice, limit, (roles[0].revision, roles[1].revision))

    def grant(self, db: Connection, task_id: str) -> None:
        if not db.execute("SELECT 1 WHERE " + _CURRENT, self.revisions).fetchone():
            raise OutboundDenied("模型配置已变化，请重新确认。")
        now = time_ns() // 1_000_000
        record = {"scope": self.scope, "notice": self.notice, "at": now, "limit": self.limit, "used": 0}
        db.execute("INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                   ("outbound:" + task_id, json.dumps(record, ensure_ascii=False), now))

    def reserve(self, task_id: str, count: int = 1, *, leave_for_model: bool = False) -> None:
        # Single atomic UPDATE shared by API, Worker and concurrent retries.
        # Keep failed attempts charged because a request may already have left the host.
        # Lookups need a subsequent model turn. Check for that room without charging it twice.
        required = count + int(leave_for_model)
        with closing(connect(self.database)) as db:
            updated = db.execute("""
                UPDATE settings
                   SET value_json = json_set(value_json, '$.used', json_extract(value_json, '$.used') + ?),
                       updated_at = ?
                 WHERE key = ? AND json_extract(value_json, '$.scope') = ?
                   AND NOT EXISTS (
                       SELECT 1 FROM tasks WHERE 'outbound:' || task_id = settings.key
                       AND status IN ('CANCELLING','CANCELLED','PAUSED')
                   )
                   AND json_extract(value_json, '$.used') + ? <= json_extract(value_json, '$.limit')
                   AND """ + _CURRENT, (count, time_ns() // 1_000_000, "outbound:" + task_id, self.scope,
                                        required, *self.revisions))
            if not updated.rowcount:
                raise OutboundDenied("外发授权不匹配或本任务的请求额度不足，已停止本次调用。")


@dataclass(frozen=True)
class TaskModel:
    backend: AgentBackendAdapter
    policy: OutboundPolicy
    task_id: str

    async def run(self, prompt: str) -> AgentTurn:
        self.policy.reserve(self.task_id)
        started = perf_counter_ns()
        try:
            turn = await self.backend.run(prompt)
        except AgentBackendError as exc:
            exc.elapsed_ms = (perf_counter_ns() - started) // 1_000_000
            raise
        return replace(turn, elapsed_ms=(perf_counter_ns() - started) // 1_000_000)


@dataclass(frozen=True)
class TaskSearch:
    source: CommunityResearch
    policy: OutboundPolicy
    task_id: str

    async def search(self, query: str, *, limit: int) -> list[dict[str, str]]:
        # CommunityResearch dispatches one request to each of two providers.
        self.policy.reserve(self.task_id, 2, leave_for_model=True)
        return await self.source.search(query, limit=limit)

    async def fetch(self, url: str) -> dict[str, str]:
        self.policy.reserve(self.task_id, leave_for_model=True)
        return await self.source.fetch(url)
