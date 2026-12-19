"""Freeze each task's outbound targets and enforce its atomic request ceiling."""

from collections.abc import Awaitable, Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, replace
import json
from os import getenv
from pathlib import Path
import re
from sqlite3 import Connection
from time import perf_counter_ns, time_ns

from reproagent.infrastructure.storage.live_budget import current
from reproagent.domain.models import canonical_json_sha256
from reproagent.domain.ports import RunnerError
from reproagent.infrastructure.search.public import CommunityResearch, providers
from reproagent.infrastructure.search.importer import uses_legacy_import_api
from reproagent.infrastructure.storage.database import connect

from .adapters import AgentBackendAdapter, AgentBackendError, AgentTurn, JSON, ModelAdapter
from .catalog import Binding, Directory, Unavailable
from .retry import attempt_number
from .runtime import MODEL_ROLES, ModelRole, RuntimeConfigurationError
from .settings import RoleSettings, runtime_roles


# A grant made before general HTTPS reads contains its original disclosure.
_LEGACY_DOCUMENTS = re.compile(r"公开资料 · [^\n]+并可能读取 [^\n]+官方文档。")
_PREVIOUS_NOTICE = (
    "公开资料 · 导入链接时向 GitHub 或 Stack Exchange 提交资源标识。"
    "检索时向两者发送公开技术关键词，并可能访问检索结果中链接的公开 HTTPS 网页。"
)


_MATERIAL_NOTICE = "可在任务预算内获取公开 HTTPS 仓库和数据，并通过允许的包源准备处理工具。"
_DOCUMENT_NOTICE = (
    "公开资料 · 导入公开 HTTPS 网页或向 GitHub、Stack Exchange 提交资源标识。"
    "检索时向 GitHub、Stack Exchange、PyPI 发送公开技术关键词，证据不足时可补充 Brave Search，并可能读取公开 HTTPS 网页。"
)

_PUBLIC_NOTICE = _DOCUMENT_NOTICE + _MATERIAL_NOTICE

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
        raise OutboundDenied("外发范围已变更。请在当前对话重新选择模型。")


class OutboundDenied(RunnerError):
    """The task has no matching consent or no remaining request allowance."""


class RequestLimitExceeded(OutboundDenied):
    """Only a shortage of request allowance can be addressed by a budget decision."""

    def __init__(self, minimum: int):
        self.minimum = minimum
        super().__init__("外发请求额度不足。请在「人工审批」中选择是否追加额度。")


@dataclass(frozen=True)
class OutboundPolicy:
    database: Path
    scope: str
    notice: str
    limit: int
    revisions: tuple[int, int] = (1, 1)

    bindings: dict[ModelRole, Binding] | None = None
    selection_revision: int = 1
    pinned_role: ModelRole | None = None

    @staticmethod
    def request_limit() -> int:
        try:
            limit = int(getenv("REPROAGENT_REQUEST_LIMIT", "1000"))
            if not 1 <= limit <= 2**31 - 1:
                raise ValueError
        except ValueError:
            raise RuntimeConfigurationError("Set a positive per-task REPROAGENT_REQUEST_LIMIT.") from None
        return limit

    @classmethod
    def configured(cls, database: Path, roles: tuple[RoleSettings, RoleSettings] | None = None,
                   *, prior_notice: str = "", limit: int | None = None) -> "OutboundPolicy":
        if limit is None:
            limit = cls.request_limit()
        roles = roles or runtime_roles(database)
        research, execution = (role.config for role in roles)
        rule = ("失败和重试也计数。" if "失败和重试也计数" in prior_notice
                else "模型按逻辑请求计数，同一请求的瞬态错误最多重试 5 次，每次实际用量均计入预算。")
        notice = (
            f"Research · {research.destination}\n"
            "用于澄清、研究和补研。发送对话、附件片段、目标与环境、公开资料、方案、反馈、阻塞描述和工件摘录。\n\n"
            f"Execution · {execution.destination}\n"
            "用于执行与修复。发送候选方案、目标与环境、复现步骤、验收条件、可写文件路径与片段、检查输出和工件引用。\n\n"
            f"{_PUBLIC_NOTICE}\n\n"
            f"模型请求使用各自的鉴权信息。本任务最多使用 {limit} 次模型调用或资料请求。{rule}"
            "该额度仅统计请求次数。"
        )
        if "失败和重试也计数" in prior_notice:
            notice = notice.replace("资料请求。失败", "资料请求，失败")
        # Rebuild the old hash with only the frozen public paragraph. Recompute the
        # destinations, model identities, request ceiling and catalog fingerprints.
        if legacy := _LEGACY_DOCUMENTS.search(prior_notice):
            notice = notice.replace(_PUBLIC_NOTICE, legacy[0])
        elif _PREVIOUS_NOTICE in prior_notice:
            notice = notice.replace(_PUBLIC_NOTICE, _PREVIOUS_NOTICE)
        elif _DOCUMENT_NOTICE in prior_notice and _MATERIAL_NOTICE not in prior_notice:
            notice = notice.replace(_PUBLIC_NOTICE, _DOCUMENT_NOTICE)
        legacy_notice = notice + "是否允许本任务按以上范围发送数据？"
        scope = canonical_json_sha256([legacy_notice, research.public_scope, execution.public_scope])
        return cls(database, scope, notice, limit, (roles[0].revision, roles[1].revision))

    @classmethod
    def resolve(cls, path, directory: Directory, record=None, changes=None):
        """Use frozen key references for unchanged roles, even if the provider default moved."""
        record = record or {}
        changes = changes or {}
        if record.get("pending") and record["pending"] not in changes:
            raise Unavailable()
        bindings = {}
        for role in MODEL_ROLES:
            saved = record.get("bindings", {}).get(role)
            pinned = Binding.model_validate(saved) if saved and role not in changes else None
            selected = pinned.model_id if pinned else changes.get(role, directory.catalog.defaults[role])
            bindings[role] = directory.bind(role, selected, pinned=pinned)
        roles = tuple(directory.settings(role, bindings[role]) for role in MODEL_ROLES)
        policy = cls.configured(path, roles, prior_notice=(record.get("notice", "") if not changes else
                                    "失败和重试也计数" if "失败和重试也计数" in record.get("notice", "") else ""),
                                limit=cls.task_limit(record))
        # Existing grants use the original public scope until their first explicit switch.
        scope = policy.scope
        if changes or record.get("catalog_scope") or (directory.stored and not record):
            scope = canonical_json_sha256([scope, *[b.fingerprint for b in bindings.values()]])
        return replace(policy, scope=scope, bindings=bindings, selection_revision=record.get("revision", 1))

    @classmethod
    def task_limit(cls, record):
        # Defaults apply at creation. A configured host override must still match the
        # original policy, even when the user later increased this task's allowance.
        configured = cls.request_limit()
        if not record or "limit" not in record:
            return configured
        if (getenv("REPROAGENT_REQUEST_LIMIT") is not None
                and record.get("initial_limit", record["limit"]) != configured):
            raise Unavailable()
        return record["limit"]

    @classmethod
    def increase_limit(cls, path, db, task_id, new_limit, now):
        record = grant_record(db, task_id)
        if not record or not record["limit"] < new_limit <= 2**31 - 1:
            raise OutboundDenied("请提高本任务的外发请求上限。")
        directory = Directory.load(db)
        if cls.resolve(path, directory, record).scope != record["scope"]:
            raise OutboundDenied("授权范围已变化，请重新核对模型。")
        previous = record.copy()
        history = previous.pop("history", [])
        record.setdefault("initial_limit", record["limit"])
        record.update(limit=new_limit, revision=record.get("revision", 1) + 1, at=now, history=[*history, previous])
        policy = cls.resolve(path, directory, record)
        record.update(scope=policy.scope, notice=policy.notice)
        db.execute("UPDATE settings SET value_json=?,updated_at=? WHERE key=?",
                   (json.dumps(record, ensure_ascii=False), now, "outbound:" + task_id))

    @classmethod
    def lookup(cls, path, task_id=None, *, db=None):
        if db is None:
            with closing(connect(path)) as connection:
                connection.execute("BEGIN")
                return cls.lookup(path, task_id, db=connection)
        record = grant_record(db, task_id) if task_id else None
        try:
            return cls.resolve(path, Directory.load(db), record)
        except Unavailable:
            return cls(path, "unavailable", str(Unavailable()), cls.request_limit())

    def snapshot(self, now):
        data = dict(scope=self.scope, notice=self.notice, at=now, revision=self.selection_revision)
        if self.bindings:
            data["bindings"] = {role: binding.model_dump() for role, binding in self.bindings.items()}
            data["catalog_scope"] = True
        return data

    def grant(self, db: Connection, task_id: str) -> None:
        now = time_ns() // 1_000_000
        record = self.snapshot(now)
        if self.bindings:
            directory = Directory.load(db)
            try:
                if not directory.stored and self.scope == self.configured(self.database, tuple(
                    directory.settings(role, self.bindings[role]) for role in MODEL_ROLES
                )).scope:
                    record["catalog_scope"] = False
                current = self.resolve(self.database, directory, record)
            except Unavailable:
                raise OutboundDenied("模型配置已变化，请重新选择模型。") from None
            if current.scope != self.scope:
                raise OutboundDenied("模型配置已变化，请重新选择模型。")
        elif self.scope == "unavailable" or not db.execute("SELECT 1 WHERE " + _CURRENT, self.revisions).fetchone():
            raise OutboundDenied("模型配置已变化，请重新选择模型。")
        record.update(limit=self.limit, used=0)
        db.execute("INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                   ("outbound:" + task_id, json.dumps(record, ensure_ascii=False), now))

    def check_current(self, db: Connection, task_id: str) -> None:
        record = grant_record(db, task_id)
        denied = OutboundDenied("模型配置或授权已变化，请在当前对话重新选择模型。")
        if not record:
            raise denied
        if not self.bindings:
            if record["scope"] != self.scope or not db.execute("SELECT 1 WHERE " + _CURRENT, self.revisions).fetchone():
                raise denied
            return
        directory = Directory.load(db)
        try:
            if self.pinned_role:
                # Only a turn already admitted against that exact revision can finish on it.
                match = next((r for r in [record, *record.get("history", [])]
                              if r["scope"] == self.scope and r.get("revision", 1) == self.selection_revision), None)
                # Only this live turn can adopt a grant just extended by its own approval.
                live = current.get()
                extended = (live and live.grants.get("requests") == record["limit"]
                            and record.get("bindings") == (match or {}).get("bindings"))
                if not match or (self.limit != self.task_limit(record) and not extended):
                    raise denied
                directory.settings(self.pinned_role, self.bindings[self.pinned_role])
            elif record["scope"] != self.scope or self.resolve(self.database, directory, record).scope != self.scope:
                raise denied
        except Unavailable:
            raise denied from None

    def reserve(self, task_id: str, count: int = 1, *, leave_for_model: bool = False, public_page: bool = False,
                extended: bool = False, import_url: str | None = None) -> None:
        with closing(connect(self.database)) as db:
            db.execute("BEGIN IMMEDIATE")
            self.check_current(db, task_id)
            if (extended or (import_url and not uses_legacy_import_api(import_url))) and _DOCUMENT_NOTICE not in self.notice:
                raise OutboundDenied("原任务未授权新增公开来源，可在当前对话重新选择模型。")
            if public_page and _LEGACY_DOCUMENTS.search(self.notice):
                raise OutboundDenied("原任务未授权通用网页读取，可在当前对话重新选择模型。")
            updated = db.execute("""
                UPDATE settings
                   SET value_json = json_set(value_json, '$.used', json_extract(value_json, '$.used') + ?),
                       updated_at = ?
                 WHERE key = ? AND NOT EXISTS (
                       SELECT 1 FROM tasks WHERE 'outbound:' || task_id = settings.key
                       AND status IN ('CANCELLING','CANCELLED','PAUSED')
                   )
                   AND json_extract(value_json, '$.used') + ? <= json_extract(value_json, '$.limit')
            """, (count, time_ns() // 1_000_000, "outbound:" + task_id, count + int(leave_for_model)))
            if not updated.rowcount:
                status = db.execute("SELECT status FROM tasks WHERE task_id=?", (task_id,)).fetchone()
                grant = grant_record(db, task_id)
                minimum = grant["used"] + count + int(leave_for_model)
                if status and status[0] not in ("CANCELLING", "CANCELLED", "PAUSED") and minimum > grant["limit"]:
                    raise RequestLimitExceeded(minimum)
                raise OutboundDenied("外发授权不匹配或本任务的请求额度不足，已停止本次调用。")
            db.execute("COMMIT")


async def reserve_live(policy, task_id, count=1, **options):
    gate = current.get()
    if gate:
        await gate.ready()
    while True:
        try:
            return policy.reserve(task_id, **options) if count == 1 and not options else policy.reserve(task_id, count, **options)
        except RequestLimitExceeded as error:
            if not gate:
                raise
            with closing(connect(policy.database)) as db:
                limit = grant_record(db, task_id)["limit"]
            await gate.extend("requests", limit, error.minimum, 2**31 - 1)


def grant_record(db, task_id):
    row = db.execute("SELECT value_json FROM settings WHERE key=?", ("outbound:" + task_id,)).fetchone()
    return json.loads(row[0]) if row else None


@dataclass(frozen=True)
class TaskModel:
    backend: AgentBackendAdapter
    policy: OutboundPolicy
    task_id: str

    @property
    def supports_tools(self):
        return isinstance(self.backend, ModelAdapter)

    async def run(self, prompt: str) -> AgentTurn:
        return await self._request(lambda: self.backend.run(prompt))

    async def complete(
        self, messages: Sequence[JSON], *, tools: Sequence[JSON] = (), tool_choice: str | JSON | None = None,
    ) -> AgentTurn:
        backend = self.backend
        if not isinstance(backend, ModelAdapter):
            raise OutboundDenied("当前后端未启用多轮工具调用。")
        return await self._request(lambda: backend.complete(messages, tools=tools, tool_choice=tool_choice))

    async def _request(self, invoke: Callable[[], Awaitable[AgentTurn]]) -> AgentTurn:
        retry = attempt_number.get() and "按逻辑请求计数" in self.policy.notice
        if retry:
            await reserve_live(self.policy, self.task_id, 0)
        else:
            await reserve_live(self.policy, self.task_id)
        started = perf_counter_ns()
        try:
            turn = await invoke()
        except AgentBackendError as exc:
            exc.elapsed_ms = (perf_counter_ns() - started) // 1_000_000
            raise
        return replace(turn, elapsed_ms=(perf_counter_ns() - started) // 1_000_000)


@dataclass(frozen=True)
class TaskSearch:
    source: CommunityResearch
    policy: OutboundPolicy
    task_id: str

    async def search(self, query: str, *, limit: int, sources=None) -> list[dict[str, str]]:
        selected = providers(query, sources)
        if not selected:
            return [{"warning": "source_unavailable_or_invalid_package"}]
        await reserve_live(self.policy, self.task_id, len(selected), leave_for_model=True,
                            extended=bool({"brave", "pypi"}.intersection(selected)))
        return await self.source.search(query, limit=limit, **({"sources": selected} if sources else {}))

    async def fetch(self, url: str, **page) -> dict[str, str]:
        await reserve_live(self.policy, self.task_id, leave_for_model=True, public_page=True)
        return await self.source.fetch(url, **page)
