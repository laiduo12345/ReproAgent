"""Reopen one failed research round without reopening any execution permissions."""
import json
import re
from uuid import uuid4

from pydantic import BaseModel, Field

from reproagent.domain.models import PlanDraft, VersionRef
from reproagent.domain.ports import ResearchResult, RunnerError
from reproagent.domain.reproduction import offline_trigger_problem
from reproagent.infrastructure.agent.outbound import OutboundDenied

from .commands import CommandConflict, TaskCommand, change_status, check_revision, perform, setting
from .research_review import _archive
from .task_control import verify_output_artifacts


class RetryResearch(TaskCommand):
    goal_version: VersionRef


class RevalidateResearch(RetryResearch):
    failed_job_id: str
    draft_version: VersionRef


class Assessment(BaseModel):
    accepted: list[str]
    rejected: dict[str, str] = Field(default_factory=dict)


def failed_job(db, task):
    if task.status != "FAILED" or not task.goal_version:
        return None
    row = db.execute("""SELECT j.job_id,j.payload_json FROM research_outcomes o JOIN jobs j USING(task_id, job_id)
                        WHERE o.task_id=? AND o.task_revision=? AND j.kind='research' AND j.status='FAILED'
                        AND json_extract(o.outcome_json,'$.status')='failed'""",
                     (task.task_id, task.revision)).fetchone()
    if not row:
        return None
    payload = json.loads(row[1])
    if payload.get("goal_version") != task.goal_version.model_dump():
        return None
    return row[0], payload


def original_plan(payload):
    return (payload.get("research_feedback") or {}).get("draft_version") or (payload.get("conversation") or {}).get("plan")


def recover(path, task_id, job_id, command, scope, version=None):
    def apply(db, task, now):
        check_revision(task, command)
        if (setting(db, "outbound:" + task_id) or {}).get("scope") != scope:
            raise OutboundDenied("外发授权已变化，请核对当前授权。")
        failure = failed_job(db, task)
        if not failure or failure[0] != job_id or task.goal_version != command.goal_version:
            raise CommandConflict("stale_revision", "失败轮次或目标已变化，请刷新后再试。")
        payload = failure[1]
        payload.pop("revalidate", None)
        if version is not None:
            ref = command.draft_version
            if version != ref.version or ref.model_dump() != original_plan(payload):
                raise CommandConflict("stale_revision", "只能校验本轮引用的历史方案。")
            old = _archive(db, task_id, ref)
            if old.goal_version != task.goal_version:
                raise CommandConflict("invalid_transition", "目标版本已变化，不能沿用旧方案。")
            payload["revalidate"] = ref.model_dump()
        payload["resume_from"] = job_id
        new_id = "job-" + uuid4().hex
        db.execute("""INSERT INTO jobs(job_id,task_id,operation_id,kind,payload_json,created_at,updated_at)
                      VALUES(?,?,?,'research',?,?,?)""",
                   (new_id, task_id, "resume:" + command.command_id, json.dumps(payload), now, now))
        revision = change_status(path, db, task_id, "RESEARCHING", now)
        return dict(task_id=task_id, revision=revision, status="RESEARCHING", waiting_reason=None, job_id=new_id)
    return perform(path, task_id, "revalidate" if version is not None else "retry_research", command, apply,
                   target=f"{job_id}:{version}")


async def revalidate(path, context, workflow, goal, old: PlanDraft, payload, inputs):
    if old.goal_version != goal.reference() or old.task_id != goal.task_id:
        raise RunnerError("旧方案目标不匹配。")
    if old.execution_scope.experiment and (problem := offline_trigger_problem(old.reproduction_steps)):
        raise RunnerError(problem["message"])
    if not await verify_output_artifacts(path, old.model_dump(mode="json")):
        raise RunnerError("旧版校验脚本或证据工件不可用。")
    mounted = {item.path: item.artifact for item in old.verification_oracle.files}
    if any(mounted.get(item.path) != item.artifact for item in inputs):
        raise RunnerError("已确认的实验输入与旧版不一致。")
    for fact in goal.environment:
        if fact.name.casefold().startswith("python") and fact.value:
            version = re.search(r"\d+\.\d+", fact.value)
            runtime = old.environment_spec.python_version or old.environment_spec.base_image
            if version and version.group() not in runtime:
                raise RunnerError("旧方案的 Python 环境不匹配。")
    feedback = (payload.get("research_feedback") or payload.get("conversation") or {}).get("feedback", "")
    candidates = old.candidates
    excluded = []
    agent = workflow.research
    if hasattr(agent, "assess_plan"):
        assessment = await agent.assess_plan(context, goal, old, feedback)
        candidates = tuple(c for c in candidates if c.candidate_id in assessment.accepted
                           and c.candidate_id not in assessment.rejected)
        for item in old.candidates:
            if item not in candidates:
                excluded.append(item.title + "：" + assessment.rejected.get(item.candidate_id, "无法证实适用性"))
    elif re.search(r"必须|禁止|不能|不得|更改|改为|替换|only|must|without", feedback, re.I):
        raise RunnerError("离线模式无法校验新增的限制条件。")
    if not candidates:
        raise RunnerError("没有方案通过校验。" + "；".join(excluded)[:500])
    fields = old.model_dump(exclude={"content_hash"})
    fields.update(candidates=candidates, budget=context.approved_budget or old.budget)
    draft = PlanDraft.freeze(**fields)
    result = ResearchResult(evidence=draft.source_evidence, candidates=candidates,
                            proposed_scope=draft.execution_scope, reproduction_steps=draft.reproduction_steps,
                            environment_spec=draft.environment_spec, oracle_draft=draft.verification_oracle,
                            warnings=(f"已重新校验旧版 v{old.version}，请重新确认执行选择。", *excluded))
    return draft, result
