"""Review history with immutable, task-scoped snapshots and actual selections."""

from contextlib import closing
import json

from fastapi import APIRouter, Request
from reproagent.application import uploads, research_chat, research_recovery
from reproagent.application.commands import replay_command, setting
from reproagent.infrastructure.search.importer import UnsupportedSource
from reproagent.domain.ports import RunnerError
from pydantic import BaseModel

from reproagent.application.research_review import ResearchFeedback, submit_feedback
from reproagent.domain.models import GoalCardVersion, IssuePackageVersion, PlanDraft as StoredPlan
from reproagent.infrastructure.storage.database import connect

from .schemas import PlanDraft
from .tasks import CONFIRMATION_CONFLICT, NOT_FOUND, OUTBOUND_DENIED, Services, WritableServices, _error

router = APIRouter(prefix="/api/tasks/{id}/research", responses={404: NOT_FOUND})


class ResearchReceipt(BaseModel):
    task_id: str
    revision: int
    status: str
    waiting_reason: str | None
    job_id: str | None


class ReviewedDraft(BaseModel):
    draft: PlanDraft
    confirmable: bool
    base_version: int | None = None
    source_run_id: str | None = None


class FrozenPackage(BaseModel):
    package: IssuePackageVersion
    run_ids: list[str]


class ResearchVersions(BaseModel):
    revision: int
    goals: list[GoalCardVersion]
    failed_job_id: str | None = None
    recoverable: bool | None = None
    active_job_id: str | None = None
    analyzing_execution: bool = False
    can_continue: bool = False
    trigger_notice: str | None = None
    options: str | None = None
    drafts: list[ReviewedDraft]
    packages: list[FrozenPackage]


@router.post("/messages", status_code=202, responses={403: OUTBOUND_DENIED, 409: CONFIRMATION_CONFLICT})
async def message(id: str, body: research_chat.ResearchMessage, services: WritableServices,
                  request: Request) -> ResearchReceipt:
    path = services.tasks.path
    previous = replay_command(path, id, "research_chat", body)
    if previous:
        return ResearchReceipt(**previous)
    source, imported = None, ""
    if body.url:
        if not services.importer:
            raise _error(403, "outbound_denied", "离线模式请粘贴讨论内容。")
        if services.outbound:
            services.outbound.reserve(id, import_url=body.url)
        try:
            source, imported = await services.importer.load(body.url)
        except UnsupportedSource as exc:
            raise _error(400, "unsupported_url", str(exc)) from exc
        except RunnerError as exc:
            raise _error(502, "import_failed", str(exc)) from exc
    files = await uploads.materialize(services, id, body.attachment_ids)
    if await request.is_disconnected():
        raise _error(409, "confirmation_conflict", "已取消提交。")
    scope = services.outbound.scope if services.outbound else None
    return ResearchReceipt(**research_chat.send(path, id, body, scope, files, source, imported))


@router.post("/feedback", responses={403: OUTBOUND_DENIED, 409: CONFIRMATION_CONFLICT})
def research_feedback(id: str, body: ResearchFeedback, services: Services) -> ResearchReceipt:
    scope = services.outbound.scope if services.outbound else None
    return ResearchReceipt(**submit_feedback(services.tasks.path, id, body, scope))


@router.post("/jobs/{job_id}/retry", status_code=202, responses={403: OUTBOUND_DENIED, 409: CONFIRMATION_CONFLICT})
def retry(id: str, job_id: str, body: research_recovery.RetryResearch, services: WritableServices) -> ResearchReceipt:
    scope = services.outbound.scope if services.outbound else None
    return ResearchReceipt(**research_recovery.recover(services.tasks.path, id, job_id, body, scope))


@router.post("/versions/{version}/revalidate", status_code=202,
             responses={403: OUTBOUND_DENIED, 409: CONFIRMATION_CONFLICT})
def revalidate(id: str, version: int, body: research_recovery.RevalidateResearch,
               services: WritableServices) -> ResearchReceipt:
    scope = services.outbound.scope if services.outbound else None
    return ResearchReceipt(**research_recovery.recover(services.tasks.path, id, body.failed_job_id, body, scope, version))


@router.get("/versions")
def research_versions(id: str, services: Services) -> ResearchVersions:
    with closing(connect(services.tasks.path)) as db:
        db.execute("BEGIN")
        task = services.tasks.get_task(id, connection=db)
        goals = [GoalCardVersion.model_validate_json(raw) for raw, in db.execute(
            "SELECT snapshot_json FROM goal_versions WHERE task_id=? ORDER BY version DESC", (id,))]
        drafts = []
        for raw, active in db.execute("""
            SELECT h.snapshot_json, d.version FROM plan_history h LEFT JOIN review_drafts d
              ON d.task_id=h.task_id AND d.kind='plan' AND d.version=h.version
             WHERE h.task_id=? ORDER BY h.version DESC
        """, (id,)):
            item = StoredPlan.model_validate_json(raw)
            drafts.append(ReviewedDraft(
                **(setting(db, f"plan-origin:{id}:{item.version}") or {}),
                draft=PlanDraft(reference=item.reference(), **item.model_dump(exclude={"content_hash"})),
                confirmable=active is not None and task.waiting_reason == "confirm_package"
                            and item.goal_version == task.goal_version,
            ))
        runs = {}
        for key, version, run in db.execute(
            "SELECT package_id,package_version,run_id FROM runs WHERE task_id=? ORDER BY created_at,rowid", (id,),
        ):
            runs.setdefault((key, version), []).append(run)
        packages = [
            FrozenPackage(package=IssuePackageVersion.model_validate_json(raw), run_ids=runs.get((key, version), []))
            for key, version, raw in db.execute(
                "SELECT package_id,version,snapshot_json FROM package_versions WHERE task_id=? ORDER BY version DESC",
                (id,),
            )
        ]
        failed = research_recovery.failed_job(db, task)
        recoverable = bool(failed and drafts and research_recovery.original_plan(failed[1]) ==
                           drafts[0].draft.reference.model_dump())
        active = research_chat.active_job(db, id)
        followup = research_chat.discussion_context(db, task) if task.goal_version else None
        feedback = research_chat.execution_feedback(db, task, followup)
        trigger_notice = None
        if feedback and feedback.get("trigger_problem"):
            trigger_notice = (
                "重新核对执行记录后，发现旧方案把环境准备放进了断网复现阶段。"
                "依赖已在准备阶段安装，复现时应直接运行程序。无需给验证容器开放网络。"
                "你可以让我保留原目标，重新规划复现步骤。"
            )
        options = setting(db, "research-options:" + id) or {}
        return ResearchVersions(revision=task.revision, goals=goals, drafts=drafts, packages=packages,
                                active_job_id=active[0] if active else None, recoverable=recoverable,
                                analyzing_execution=bool(active and json.loads(active[1]).get("blocker_research")),
                                can_continue=followup is not None, trigger_notice=trigger_notice,
                                failed_job_id=failed[0] if failed else None,
                                options=options.get("text") if options.get("revision") == task.revision else None)
