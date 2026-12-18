"""The durable handoff from one completed Run to a bounded research job."""

import json
from sqlite3 import Connection
from uuid import uuid4

from pydantic import BaseModel

from reproagent.domain.models import Task, VersionRef
from reproagent.domain.ports import ExecutionBlocker, RunnerError
from reproagent.domain.research_outcome import ExecutionResearchSource


class BlockerResearch(BaseModel, frozen=True):
    package_version: VersionRef
    source: ExecutionResearchSource
    blocker: ExecutionBlocker


def enqueue_blocker_research(db: Connection, task: Task, followup: BlockerResearch, now: int) -> None:
    payload = {
        "goal_version": task.goal_version.model_dump(),
        "blocker_research": followup.model_dump(mode="json"),
    }
    db.execute("DELETE FROM review_drafts WHERE task_id=? AND kind='plan'", (task.task_id,))
    db.execute("""
        INSERT INTO jobs(job_id,task_id,operation_id,kind,payload_json,created_at,updated_at)
        VALUES (?,?,?,'research',?,?,?)
    """, ("job-" + uuid4().hex, task.task_id, "execution-blocker:" + followup.source.run_id,
          json.dumps(payload), now, now))


def verify_blocker_source(db: Connection, task: Task, followup: BlockerResearch) -> None:
    if followup.package_version != task.package_version:
        raise RunnerError("The blocked Run no longer refers to the task's confirmed package.")
    row = db.execute("""
        SELECT json_extract(result_json,'$.blocker_research') FROM runs
        WHERE task_id=? AND run_id=? AND package_id=? AND package_version=? AND status IN ('FINISHED','FAILED')
    """, (task.task_id, followup.source.run_id, followup.package_version.object_id,
          followup.package_version.version)).fetchone()
    if not row or not row[0] or BlockerResearch.model_validate_json(row[0]) != followup:
        raise RunnerError("The recorded execution blocker does not match the original Run.")
