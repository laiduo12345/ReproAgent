"""Review history with immutable, task-scoped snapshots and actual selections."""

from contextlib import closing

from fastapi import APIRouter
from pydantic import BaseModel

from reproagent.application.research_review import ResearchFeedback, submit_feedback
from reproagent.domain.models import GoalCardVersion, IssuePackageVersion, PlanDraft as StoredPlan
from reproagent.infrastructure.storage.database import connect

from .schemas import PlanDraft
from .tasks import CONFIRMATION_CONFLICT, NOT_FOUND, OUTBOUND_DENIED, Services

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


class FrozenPackage(BaseModel):
    package: IssuePackageVersion
    run_ids: list[str]


class ResearchVersions(BaseModel):
    revision: int
    goals: list[GoalCardVersion]
    drafts: list[ReviewedDraft]
    packages: list[FrozenPackage]


@router.post("/feedback", responses={403: OUTBOUND_DENIED, 409: CONFIRMATION_CONFLICT})
def research_feedback(id: str, body: ResearchFeedback, services: Services) -> ResearchReceipt:
    scope = services.outbound.scope if services.outbound else None
    return ResearchReceipt(**submit_feedback(services.tasks.path, id, body, scope))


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
        return ResearchVersions(revision=task.revision, goals=goals, drafts=drafts, packages=packages)
