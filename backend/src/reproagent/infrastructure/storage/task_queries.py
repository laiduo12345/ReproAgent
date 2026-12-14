"""Read models for the task API, backed by the same database as the Worker."""

import json
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from time import time_ns

from reproagent.domain.enums import TaskStatus
from reproagent.domain.models import Task
from reproagent.domain.research_outcome import ResearchOutcome, ResearchStatus
from reproagent.domain.state_machine import NotFound

from .database import connect
from .quota import USAGE
from .task_repository import _task_from_row


@dataclass(frozen=True, slots=True)
class TaskOverview:
    task: Task
    title: str
    latest_run_id: str | None
    research_status: ResearchStatus | None


class TaskQueries:
    def __init__(self, path: Path) -> None:
        self.path = path

    def overview(self, task_id: str) -> TaskOverview:
        with closing(connect(self.path)) as db:
            row = db.execute(_OVERVIEWS + " WHERE t.task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise NotFound("The task does not exist.")
        return _overview(row)

    def outbound_grant(self, task_id: str) -> dict | None:
        with closing(connect(self.path)) as db:
            row = db.execute("""
                SELECT s.value_json FROM tasks t
                LEFT JOIN settings s ON s.key = 'outbound:' || t.task_id
                WHERE t.task_id = ?
            """, (task_id,)).fetchone()
        if row is None:
            raise NotFound("The task does not exist.")
        return json.loads(row[0]) if row[0] is not None else None

    def list_tasks(self, status: TaskStatus | None) -> list[TaskOverview]:
        sql = _OVERVIEWS
        if status is not None:
            sql += " WHERE t.status = ?"
        sql += " ORDER BY t.updated_at DESC, t.task_id"
        with closing(connect(self.path)) as db:
            rows = db.execute(sql, (status,) if status is not None else ()).fetchall()
        return [_overview(row) for row in rows]

    def dashboard(self) -> tuple[int, int, int, int, int]:
        with closing(connect(self.path)) as db:
            return db.execute(f"""
                SELECT
                    (SELECT count(*) FROM tasks WHERE waiting_reason IN ('confirm_goal', 'confirm_package')),
                    (SELECT count(DISTINCT task_id) FROM runs WHERE status IN ('PROVISIONING', 'RUNNING')),
                    (SELECT count(DISTINCT task_id) FROM jobs WHERE status = 'QUEUED'),
                    usage.*
                FROM ({USAGE}) usage
            """, {"now": time_ns() // 1_000_000}).fetchone()

    def latest_progress(self, task_id: str) -> tuple[str, str, str | None] | None:
        with closing(connect(self.path)) as db:
            return db.execute("""
                SELECT r.run_id, r.status,
                    (SELECT json_extract(e.payload_json, '$.stage')
                       FROM events e WHERE e.task_id = r.task_id AND e.run_id = r.run_id
                         AND e.type = 'execution.stage_changed' ORDER BY e.seq DESC LIMIT 1)
                FROM runs r WHERE r.task_id = ?
                ORDER BY r.created_at DESC, r.rowid DESC LIMIT 1
            """, (task_id,)).fetchone()

    def research_outcome(self, task_id: str) -> ResearchOutcome | None:
        with closing(connect(self.path)) as db:
            row = db.execute("""
                SELECT (SELECT outcome_json FROM research_outcomes
                         WHERE task_id = t.task_id ORDER BY task_revision DESC LIMIT 1)
                  FROM tasks t WHERE t.task_id = ?
            """, (task_id,)).fetchone()
        if row is None:
            raise NotFound("The task does not exist.")
        return ResearchOutcome.model_validate_json(row[0]) if row[0] is not None else None

    def report(self, task_id: str, run_id: str) -> dict:
        with closing(connect(self.path)) as db:
            row = db.execute("""
                SELECT result_json FROM runs
                WHERE task_id = ? AND run_id = ? AND status = 'FINISHED'
            """, (task_id, run_id)).fetchone()
        if row is None or row[0] is None:
            raise NotFound("The run report has not been published.")
        result = json.loads(row[0])
        if "report" not in result:
            raise NotFound("The run report has not been published.")
        return result

    def artifact_filename(self, task_id: str, artifact_id: str) -> str:
        with closing(connect(self.path)) as db:
            row = db.execute("""
                SELECT json_extract(a.value, '$.filename')
                  FROM messages m, json_each(m.attachments_json) a
                 WHERE m.task_id = ? AND json_extract(a.value, '$.artifact_id') = ?
                 ORDER BY m.seq DESC LIMIT 1
            """, (task_id, artifact_id)).fetchone()
            if row is not None:
                return row[0] or artifact_id

            if db.execute("""
                SELECT 1 FROM review_drafts d, json_each(d.snapshot_json, '$.verification_oracle.files') f
                 WHERE d.task_id = ? AND d.kind = 'plan' AND json_extract(f.value, '$.artifact.artifact_id') = ?
                 UNION ALL
                SELECT 1 FROM package_versions p, json_each(p.snapshot_json, '$.verification_oracle.files') f
                 WHERE p.task_id = ? AND json_extract(f.value, '$.artifact.artifact_id') = ?
                 LIMIT 1
            """, (task_id, artifact_id, task_id, artifact_id)).fetchone():
                return artifact_id

            row = db.execute("""
                SELECT CASE
                    WHEN json_extract(r.result_json, '$.report.artifact_id') = :artifact THEN 'report.json'
                    WHEN json_extract(r.result_json, '$.reproduction_package.artifact_id') = :artifact THEN 'reproduction.zip'
                    ELSE :artifact END
                  FROM runs r WHERE r.task_id = :task AND r.status = 'FINISHED'
                    AND (json_extract(r.result_json, '$.report.artifact_id') = :artifact
                      OR json_extract(r.result_json, '$.reproduction_package.artifact_id') = :artifact
                      OR json_extract(r.result_json, '$.manifest.patch.artifact_id') = :artifact
                      OR EXISTS (
                        SELECT 1 FROM json_each(r.result_json, '$.artifacts') a
                         WHERE json_extract(a.value, '$.artifact_id') = :artifact
                      )
                      OR EXISTS (
                        SELECT 1 FROM json_tree(r.result_json, '$.verification') a
                         WHERE a.key = 'artifact_id' AND a.value = :artifact
                      )
                      OR EXISTS (
                        SELECT 1 FROM json_each(r.result_json, '$.attempts') attempt
                         WHERE json_extract(attempt.value, '$.run_id') = r.run_id
                           AND (json_extract(attempt.value, '$.patch.artifact_id') = :artifact
                             OR EXISTS (
                               SELECT 1 FROM json_each(attempt.value, '$.artifacts') a
                                WHERE json_extract(a.value, '$.artifact_id') = :artifact
                             ))
                      )
                      OR EXISTS (
                        SELECT 1 FROM json_tree(r.result_json, '$.verifications') a
                        WHERE a.key = 'artifact_id' AND a.value = :artifact
                      ))
                 ORDER BY r.created_at DESC, r.rowid DESC LIMIT 1
            """, {"task": task_id, "artifact": artifact_id}).fetchone()
        if row is None:
            raise NotFound("The artifact does not belong to this task.")
        return row[0]


_OVERVIEWS = """
    SELECT t.task_id, t.status, t.waiting_reason, t.revision, t.created_at, t.updated_at,
           g.goal_id, g.version, g.content_hash, p.package_id, p.version, p.content_hash,
           coalesce(json_extract(d.snapshot_json, '$.goal.value'),
                    json_extract(g.snapshot_json, '$.goal.value'), t.task_id),
           (SELECT run_id FROM runs WHERE task_id = t.task_id
             ORDER BY created_at DESC, rowid DESC LIMIT 1),
           (SELECT json_extract(outcome_json, '$.status') FROM research_outcomes
             WHERE task_id = t.task_id ORDER BY task_revision DESC LIMIT 1)
      FROM tasks t
      LEFT JOIN goal_versions g
        ON (g.task_id, g.goal_id, g.version) = (t.task_id, t.goal_id, t.goal_version)
      LEFT JOIN package_versions p
        ON (p.task_id, p.package_id, p.version) = (t.task_id, t.package_id, t.package_version)
      LEFT JOIN review_drafts d ON d.task_id = t.task_id AND d.kind = 'goal'
"""


def _overview(row: tuple) -> TaskOverview:
    task_id, *fields, title, run_id, research_status = row
    return TaskOverview(_task_from_row(task_id, fields), title, run_id, research_status)
