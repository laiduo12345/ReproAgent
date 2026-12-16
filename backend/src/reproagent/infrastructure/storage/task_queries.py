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
    control: dict | None = None
    origin: dict | None = None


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

    def runs(self, task_id: str, run_id: str | None = None) -> list[dict]:
        """Bind versions to this run, independently of the task's current draft."""
        with closing(connect(self.path)) as db:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM tasks WHERE task_id = ?", (task_id,)).fetchone():
                raise NotFound("The task does not exist.")
            rows = db.execute("""
                SELECT r.run_id, r.kind, r.status, r.created_at, r.updated_at, r.verification_verdict,
                       p.package_id, p.version, p.content_hash, p.goal_id, p.goal_version, p.goal_content_hash,
                       json_extract(p.snapshot_json, '$.selected_candidate_ids'),
                       (SELECT c.confirmation_id FROM confirmations c WHERE c.task_id = r.task_id
                          AND c.package_id = p.package_id AND c.target_version = p.version
                          AND 'run-' || c.confirmation_id = r.run_id),
                       CASE WHEN r.status = 'FINISHED' THEN json_extract(r.result_json, '$.report') END,
                       CASE WHEN r.status = 'FINISHED' THEN json_extract(r.result_json, '$.reproduction_package') END,
                       CASE WHEN :run IS NOT NULL THEN p.snapshot_json END,
                       CASE WHEN :run IS NOT NULL AND r.status = 'FINISHED' THEN r.result_json END,
                       (SELECT json_extract(j.payload_json,'$.source_run_id') FROM jobs j
                         WHERE j.task_id=r.task_id AND j.run_id=r.run_id ORDER BY j.rowid DESC LIMIT 1)
                  FROM runs r LEFT JOIN package_versions p
                    ON p.task_id = r.task_id AND p.package_id = r.package_id AND p.version = r.package_version
                 WHERE r.task_id = :task AND (:run IS NULL OR r.run_id = :run)
                 ORDER BY r.created_at DESC, r.rowid DESC
            """, {"task": task_id, "run": run_id}).fetchall()
        if run_id is not None and not rows:
            raise NotFound("The run does not belong to this task.")
        return [_run(task_id, row) for row in rows]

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

            if db.execute("""
                SELECT 1 FROM settings s, json_each(s.value_json, '$.artifacts') a
                 WHERE s.key GLOB 'approval:*' AND json_extract(s.value_json, '$.task_id') = ?
                   AND json_extract(a.value, '$.artifact_id') = ? LIMIT 1
            """, (task_id, artifact_id)).fetchone():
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
             WHERE task_id = t.task_id ORDER BY task_revision DESC LIMIT 1),
           (SELECT value_json FROM settings WHERE key = 'control:' || t.task_id),
           (SELECT value_json FROM settings WHERE key = 'origin:' || t.task_id)
      FROM tasks t
      LEFT JOIN goal_versions g
        ON (g.task_id, g.goal_id, g.version) = (t.task_id, t.goal_id, t.goal_version)
      LEFT JOIN package_versions p
        ON (p.task_id, p.package_id, p.version) = (t.task_id, t.package_id, t.package_version)
      LEFT JOIN review_drafts d ON d.task_id = t.task_id AND d.kind = 'goal'
"""


def _run(task_id: str, row: tuple) -> dict:
    (run_id, kind, status, created, updated, verdict, package_id, version, digest, goal_id, goal_version,
     goal_hash, selected, confirmation, report, archive, snapshot, result, source) = row
    return {
        "task_id": task_id, "run_id": run_id, "kind": kind, "status": status,
        "created_at": created, "updated_at": updated, "verdict": verdict, "confirmation_id": confirmation, "source_run_id": source,
        "package_version": dict(object_id=package_id, version=version, content_hash=digest) if package_id else None,
        "goal_version": dict(object_id=goal_id, version=goal_version, content_hash=goal_hash) if goal_id else None,
        "selected_candidate_ids": json.loads(selected) if selected else [],
        "report": json.loads(report) if report else None,
        "reproduction_package": json.loads(archive) if archive else None,
        "snapshot": json.loads(snapshot) if snapshot else {},
        "result": json.loads(result) if result else {},
    }


def _overview(row: tuple) -> TaskOverview:
    task_id, *fields, title, run_id, research_status, control, origin = row
    return TaskOverview(_task_from_row(task_id, fields), title, run_id, research_status,
                        json.loads(control) if control else None, json.loads(origin) if origin else None)
