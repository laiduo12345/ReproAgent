"""Revise exactly the reviewed plan without launching research or changing other tasks."""

from contextlib import closing
from datetime import UTC, datetime
from uuid import uuid4

from pydantic import BaseModel

from reproagent.domain.models import PlanDraft, ResourceLimits, VersionRef
from reproagent.infrastructure.storage.budget_defaults import DEFAULT_RESOURCES, initial_resources, task_resources
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.infrastructure.storage.resources import retained_bytes
from reproagent.infrastructure.storage.task_repository import TaskRepository, _read_draft

from .commands import CommandConflict, TaskCommand, check_revision, perform, put


class ResourceUpdate(TaskCommand):
    reviewed: VersionRef
    resources: ResourceLimits


class TaskResources(BaseModel):
    revision: int
    initial: ResourceLimits
    effective: ResourceLimits
    disk_used_bytes: int
    reviewed: VersionRef | None


def read_resources(path, task_id):
    with closing(connect(path)) as db:
        db.execute("BEGIN")
        task = TaskRepository(path).get_task(task_id, connection=db)
        plan = _read_draft(db, task_id, "plan", PlanDraft)
        initial = initial_resources(db, task_id)
        effective = task_resources(db, task_id) or DEFAULT_RESOURCES
        if plan:
            env = plan.environment_spec
            effective = ResourceLimits(cpu_millicores=env.cpu_millicores, memory_bytes=env.memory_bytes,
                                       disk_bytes=env.disk_bytes or effective.disk_bytes)
        return TaskResources(revision=task.revision, initial=initial or effective, effective=effective,
                             disk_used_bytes=retained_bytes(db, task_id), reviewed=plan.reference() if plan else None)


def revise_resources(path, task_id, command: ResourceUpdate):
    def apply(db, task, now):
        check_revision(task, command)
        draft = _read_draft(db, task_id, "plan", PlanDraft)
        if task.waiting_reason != "confirm_package" or not draft or draft.reference() != command.reviewed:
            raise CommandConflict("stale_revision", "方案已经变化，请重新审阅。")
        if draft.verification_oracle.recheck:
            raise CommandConflict("repair_locked", "仅重新验证须保留原环境，请重新执行完整方案后再调整。")
        used = retained_bytes(db, task_id)
        if used >= command.resources.disk_bytes:
            raise CommandConflict("disk_in_use", f"磁盘额度必须高于本任务已占用的 {used:,} 字节。")
        if not initial_resources(db, task_id):
            # Preserve the original values on the first edit of a pre-migration plan.
            env = draft.environment_spec
            initial = dict(cpu_millicores=env.cpu_millicores, memory_bytes=env.memory_bytes,
                           disk_bytes=env.disk_bytes or DEFAULT_RESOURCES.disk_bytes)
            put(db, "legacy-resources:" + task_id, {"resources": initial}, now)
        limits = command.resources.model_dump()
        put(db, "resources:" + task_id, limits, now)
        fields = draft.model_dump(exclude={"content_hash"})
        fields["environment_spec"].update(limits)
        fields["version"] += 1
        updated = PlanDraft.freeze(**fields)
        result = TaskRepository(path).commit_transition(
            task_id, task.revision, updated, at=datetime.fromtimestamp(now / 1000, UTC), connection=db,
        )
        put(db, f"plan-origin:{task_id}:{updated.version}", {"base_version": draft.version}, now)
        state = result.task
        events = EventRepository(path)
        for kind, payload in (
            ("plan.updated", {"version": updated.reference().model_dump()}),
            ("task.status_changed", {"status": state.status, "waiting_reason": state.waiting_reason,
                                     "revision": state.revision}),
        ):
            events.append(event_id=uuid4().hex, task_id=task_id, type=kind, timestamp=now, payload=payload, connection=db)
        return TaskResources(revision=state.revision, initial=initial_resources(db, task_id) or DEFAULT_RESOURCES,
                             effective=command.resources, disk_used_bytes=used,
                             reviewed=updated.reference()).model_dump(mode="json")

    return perform(path, task_id, "revise_resources", command, apply)
