"""Conversation commands are fenced by the same revision and lease as plan publication."""
from datetime import UTC, datetime
import json
import re
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from reproagent.domain.enums import FactLevel
from reproagent.domain.models import EnvironmentFact, GoalCardVersion, GoalFact, PlanDraft, TaskMessage, VersionRef
from reproagent.domain.reproduction import offline_trigger_problem
from reproagent.domain.research_outcome import ResearchOutcome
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


def outcome_reply(outcome: ResearchOutcome, error: str | None) -> str | None:
    if outcome.status == "failed":
        reason = {
            "HostDiskFull": "本机磁盘空间不足。",
            "Interrupted": "研究进程被中断了。",
            "ApprovalUnavailable": "暂时无法完成审批。",
            "ValidationError": "研究结果没有通过格式校验。",
            "OutboundDenied": "当前授权不允许这次外发请求。",
            "ResearchInterrupted": "自动重试后仍未收到有效的研究结果。",
            "TransientModelError": "多次尝试后，模型服务仍未正常响应。",
        }.get(error, "本轮研究在生成或校验结果时中断了。")
        return reason + "你可以补充信息、和我讨论下一步，或重试本轮研究。"
    if outcome.status == "analyzed":
        return "\n\n".join((*outcome.warnings, "你想先讨论这次失败，还是让我根据这些情况调整方案？"))
    if outcome.source_execution and outcome.status in {"reviewable", "needs_input", "not_found"}:
        next_step = {
            "reviewable": "我已根据执行结果调整了方案，请先审阅。也可以告诉我你想怎么改。",
            "needs_input": "请补充以上信息，我们再一起确定下一步。",
            "not_found": "暂时没有找到可行的新方案，我们可以换个方向继续讨论。",
        }[outcome.status]
        return "\n\n".join((*outcome.warnings, *outcome.questions, next_step))
    return None


def discussion_context(db, task):
    """An old terminal state can reopen only its own failed research, never a successful run."""
    if task.status not in ("COMPLETED", "FAILED") and task.waiting_reason != "research_followup":
        return None
    row = db.execute("""
        SELECT o.task_revision, o.outcome_json, j.payload_json, j.status
        FROM research_outcomes o JOIN jobs j USING(task_id,job_id)
        WHERE o.task_id=? AND j.kind='research' ORDER BY o.task_revision DESC LIMIT 1
    """, (task.task_id,)).fetchone()
    if not row or json.loads(row[2]).get("goal_version") != task.goal_version.model_dump():
        return None
    outcome = ResearchOutcome.model_validate_json(row[1])
    if task.waiting_reason == "research_followup":
        return outcome
    if row[0] != task.revision:
        return None
    if task.status == "FAILED" and row[3] == "FAILED" and outcome.status == "failed":
        return outcome
    if outcome.status == "analyzed" and outcome.source_execution and task.package_version:
        return outcome
    return None


def execution_feedback(db, task, outcome):
    if not outcome or not outcome.source_execution:
        return None
    # Only the bounded public diagnostics from this run, never raw sandbox output.
    row = db.execute("""
        SELECT json_extract(r.result_json, '$.blocker_research.blocker.diagnostics'),
               json_extract(p.snapshot_json, '$.reproduction_steps'),
               json_extract(p.snapshot_json, '$.execution_scope.experiment')
        FROM runs r JOIN package_versions p USING(task_id, package_id)
        WHERE r.task_id=? AND r.run_id=? AND p.version=r.package_version
    """, (task.task_id, outcome.source_execution.run_id)).fetchone()
    if not row:
        return None
    feedback = {"stage": outcome.source_execution.kind, "diagnostics": json.loads(row[0] or "[]")[:3]}
    if row[2] and outcome.source_execution.kind == "baseline_reproduction":
        steps = json.loads(row[1])
        problem = offline_trigger_problem(tuple(steps))
        if problem and problem["code"] == "offline_trigger_contains_setup":
            feedback["trigger_problem"] = problem
    return feedback


def send(path, task_id, cmd, scope, attachments, source=None, imported=""):
    def apply(db, task, now):
        check_revision(task, cmd)
        grant = setting(db, "outbound:" + task_id)
        if (grant["scope"] if grant else None) != scope:
            raise OutboundDenied("请核对原任务的外发授权。")
        running = task.status == "RESEARCHING"
        followup = discussion_context(db, task) if task.goal_version else None
        if (task.goal_version != cmd.goal_version or
                not (running or followup or task.waiting_reason in ("confirm_package", "research_followup")) or
                setting(db, "control:" + task_id)):
            raise CommandConflict("stale_revision", "研究阶段已变化，请重新核对。")
        draft = _read_draft(db, task_id, "plan", PlanDraft)
        if not draft and followup:
            # Confirmed or superseded drafts are reference material, never executable here.
            row = db.execute("SELECT snapshot_json FROM plan_history WHERE task_id=? ORDER BY version DESC LIMIT 1",
                             (task_id,)).fetchone()
            draft = PlanDraft.model_validate_json(row[0]) if row else None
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
        failure = execution_feedback(db, task, followup) or previous_chat.get("execution_feedback")
        if failure:
            context = json.dumps(failure, ensure_ascii=False)[:1800]
        chat = dict(execution_feedback=failure, message=note.message_id, action=cmd.action, plan=reviewed, running=running,
                    citation=cmd.citation.model_dump() if cmd.citation else None,
                    feedback=(context + "\n" + note.text).strip()[-4000:],
                    return_to="research_followup" if followup else task.waiting_reason,
                    keep=prior.get("keep_candidate_ids", []))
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
    if action == "auto":
        if files or re.search("改为|换成|改成|修改目标|必须|更改|切换到|改用|调整为", text):
            action = "goal"
        elif chat["running"] or re.search("补研|补查|调查|搜索|再查|继续研究|重新研究|重新规划|调整方案", text):
            action = "research"
        elif re.search("能不能|能否|可不可以|要不要", text):
            action = "options"
        elif draft and re.search("为什么|如何|怎么|解释|依据|什么|[?？]", text):
            action = "answer"
        else:
            action = "options"
    if action == "goal":
        env = {"Python": versions[-1]} if versions and re.search("python", text, re.I) else {}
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
