"""Conversation commands are fenced by the same revision and lease as plan publication."""
from datetime import UTC, datetime
import json
import re
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from reproagent.domain.enums import FactLevel
from reproagent.domain.models import EnvironmentFact, GoalCardVersion, GoalFact, PlanDraft, TaskMessage, VersionRef
from reproagent.infrastructure.agent.outbound import OutboundDenied
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository, _read_draft, _write_draft

from .commands import CommandConflict, TaskCommand, change_status, check_revision, perform, put, setting
from .research_review import _archive
from .uploads import consume


class PlanCitation(BaseModel):
    version: VersionRef
    candidate_id: str


class ResearchMessage(TaskCommand):
    goal_version: VersionRef
    text: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    attachment_ids: tuple[str, ...] = Field(default=(), max_length=126)
    url: str | None = Field(None, max_length=2048)
    citation: PlanCitation | None = None
    action: Literal["auto", "answer", "research", "goal"] = "auto"


class Direction(BaseModel):
    reply: str = Field(min_length=1, max_length=8000, pattern=r"\S")
    action: Literal["answer", "options", "research", "goal"]
    environment: dict[str, str] = Field(default_factory=dict)
    inputs: list[str] = Field(default_factory=list)
    objective: str | None = None
    constraint: str | None = None


def active_job(db, task_id):
    return db.execute("""SELECT job_id,payload_json FROM jobs WHERE task_id=? AND kind='research'
                         AND status IN ('QUEUED','RUNNING') ORDER BY rowid DESC LIMIT 1""", (task_id,)).fetchone()


def append_message(db, path, task_id, now, **kwargs):
    note = TaskMessage(message_id=uuid4().hex, created_at=datetime.fromtimestamp(now / 1000, UTC), **kwargs)
    TaskRepository(path).add_message(task_id, note, connection=db)
    EventRepository(path).append(event_id=uuid4().hex, task_id=task_id, type="message.added",
                                 payload={"message_id": note.message_id}, timestamp=now, connection=db)
    return note


def send(path, task_id, cmd, scope, attachments, source=None, imported=""):
    def apply(db, task, now):
        check_revision(task, cmd)
        grant = setting(db, "outbound:" + task_id)
        if (grant["scope"] if grant else None) != scope:
            raise OutboundDenied("请核对原任务的外发授权。")
        running = task.status == "RESEARCHING"
        if (task.goal_version != cmd.goal_version or
                not (running or task.waiting_reason in ("confirm_package", "research_followup")) or
                setting(db, "control:" + task_id)):
            raise CommandConflict("stale_revision", "研究阶段已变化，请重新核对。")
        draft = _read_draft(db, task_id, "plan", PlanDraft)
        if draft and draft.goal_version != task.goal_version:
            draft = None
        old = active_job(db, task_id)
        previous = json.loads(old[1]) if old else {}
        if running and (not old or previous.get("blocker_research")):
            raise CommandConflict("invalid_transition", "此轮正在核对执行阻塞，请等待研究结果。")
        prior = previous.get("research_feedback", {})
        previous_chat = previous.get("conversation", {})
        ref = prior.get("draft_version") or previous_chat.get("plan")
        if not draft and ref:
            draft = _archive(db, task_id, VersionRef.model_validate(ref))
        reviewed = draft.reference().model_dump() if draft else None
        title = ""
        if cmd.citation:
            cited = _archive(db, task_id, cmd.citation.version)
            candidate = next((c for c in cited.candidates if c.candidate_id == cmd.citation.candidate_id), None)
            if candidate is None or cited.goal_version != task.goal_version or cited.reference().model_dump() != reviewed:
                raise CommandConflict("stale_revision", "引用已过期，请重新选择或移除引用。")
            title = f"引用方案 v{cited.version} · {candidate.title}\n"
        consume(db, task_id, cmd.attachment_ids)
        note = append_message(db, path, task_id, now, role="user", attachments=attachments,
                              text=title + cmd.text + ("\n" + imported[:8000] if imported else ""), source=source)
        if attachments:
            put(db, "research-files:" + note.message_id, {"inputs": []}, now)
        if old:
            db.execute("""UPDATE jobs SET status='CANCELLED',worker_id=NULL,lease_expires_at=NULL,
                          cancel_requested_at=?,updated_at=? WHERE job_id=?""", (now, now, old[0]))
        job_id = "job-" + uuid4().hex
        context = previous_chat.get("feedback") or prior.get("feedback", "")
        chat = dict(message=note.message_id, action=cmd.action, plan=reviewed, running=running,
                    citation=cmd.citation.model_dump() if cmd.citation else None,
                    feedback=(context + "\n" + note.text).strip()[-4000:],
                    return_to=task.waiting_reason, keep=prior.get("keep_candidate_ids", []))
        payload = {"goal_version": cmd.goal_version.model_dump(), "conversation": chat}
        db.execute("""INSERT INTO jobs(job_id,task_id,operation_id,kind,payload_json,created_at,updated_at)
                      VALUES (?,?,?,'research',?,?,?)""",
                   (job_id, task_id, "chat:" + cmd.command_id, json.dumps(payload), now, now))
        revision = change_status(path, db, task_id, "RESEARCHING", now)
        put(db, "research-options:" + task_id, {}, now)
        return dict(task_id=task_id, revision=revision, status="RESEARCHING", waiting_reason=None, job_id=job_id)
    return perform(path, task_id, "research_chat", cmd, apply)


def local_direction(note, chat, draft):
    """Offline adapter and explicit UI actions. Uncertain changes always need review."""
    text = note.text.split("\n", 1)[-1] if chat["citation"] else note.text
    files = [a.filename for a in note.attachments if re.search(r"\.(py|toml|ipynb|csv|json)$|requirements", a.filename, re.I)]
    if re.search("仅参考|只作参考|只看日志", text):
        files = []
    action = chat["action"]
    versions = re.findall(r"\b3\.\d{1,2}(?:\.\d+)?\b", text)
    env = {"Python": versions[-1]} if versions and re.search("python", text, re.I) else {}
    if action == "auto":
        if files or re.search("改为|换成|改成|修改目标|必须|更改|切换到|改用|调整为", text):
            action = "goal"
        elif chat["running"] or re.search("补研|补查|调查|搜索|再查|继续研究|重新研究", text):
            action = "research"
        elif re.search("能不能|能否|可不可以|要不要", text):
            action = "options"
        elif draft and re.search("为什么|如何|怎么|解释|依据|什么|[?？]", text):
            action = "answer"
        else:
            action = "options"
    if action == "goal":
        return Direction(reply="请核对变更，确认后我会按新目标继续研究。", action=action,
                         environment=env, inputs=files, constraint=None if env else text[:500])
    if action == "research":
        return Direction(reply="已收到补充条件，正在核对证据和方案。", action=action)
    answer = "当前还没有可审阅的方案。"
    if draft:
        target = (chat["citation"] or {}).get("candidate_id")
        item = next((c for c in draft.candidates if c.candidate_id == target), draft.candidates[0])
        answer = f"**{item.title}**\n\n" + (item.derivation or "依据：" + "、".join(item.evidence_ids))
        answer += "\n\n" + "\n".join("- " + step for step in item.steps)
    return Direction(reply=answer, action=action)


def propose_goal(db, path, task, goal, note, direction, now):
    def fact(text):
        return dict(value=text.strip(), level=FactLevel.CONFIRMED, source_refs=(note.message_id,))
    values = goal.model_dump(exclude={"content_hash"})
    environment = {f.name.casefold(): f for f in goal.environment}
    for name, val in direction.environment.items():
        if name.strip() and val.strip():
            key = name.strip().casefold()
            if key == "python":
                environment = {k: v for k, v in environment.items() if not k.startswith("python")}
            environment[key] = EnvironmentFact(name=name.strip(), **fact(val))
    if direction.objective and direction.objective.strip():
        values["goal"] = GoalFact(**fact(direction.objective))
    extra = []
    if direction.constraint and direction.constraint.strip():
        extra.append(GoalFact(**fact(direction.constraint)))
    inputs = [a for a in note.attachments if a.filename in direction.inputs]
    if inputs:
        put(db, "research-files:" + note.message_id, {"inputs": [a.filename for a in inputs]}, now)
        extra.extend(GoalFact(**fact(f"实验输入 {a.filename} · SHA256 {a.sha256}")) for a in inputs)
    if not (extra or direction.environment or direction.objective):
        extra.append(GoalFact(**fact(note.text[:1000])))
    values.update(version=goal.version + 1, created_at=datetime.fromtimestamp(now / 1000, UTC),
                  environment=tuple(environment.values()), constraints=(*goal.constraints, *extra))
    revised = GoalCardVersion.freeze(**values)
    _write_draft(db, revised)
    EventRepository(path).append(event_id=uuid4().hex, task_id=task.task_id, type="goal.updated",
                                 payload={"version": revised.reference().model_dump()}, timestamp=now, connection=db)
