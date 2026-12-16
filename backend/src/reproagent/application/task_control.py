"""Task controls and durable, job-bound checkpoints at dispatch/publication boundaries."""

from contextlib import closing
from pathlib import Path
from time import time_ns
from typing import Literal
from uuid import uuid4
import json

from pydantic import BaseModel

from reproagent.domain.models import ArtifactRef, canonical_json_sha256
from reproagent.domain.ports import ArtifactIntegrityError, ArtifactNotFound
from reproagent.infrastructure.agent.outbound import OutboundDenied
from reproagent.infrastructure.storage.artifacts import LocalArtifactStore
from reproagent.infrastructure.storage.database import connect

from .commands import CommandConflict, TaskCommand, change_status, check_revision, perform, put, setting


Action = Literal["pause", "resume", "cancel"]
Policy = Literal["destroy_on_stop", "retain_until_ttl"]
_ACTIVE = ("RESEARCHING", "EXECUTING")
_TERMINAL = ("CANCELLED", "COMPLETED", "FAILED", "CANCELLING")
_CHECKPOINT_TTL_MS = 86_400_000


class CancelCommand(TaskCommand):
    retention_policy: Policy = "destroy_on_stop"


class Checkpoint(BaseModel):
    checkpoint_id: str
    job_id: str
    operation_id: str
    boundary: Literal["dispatch", "publication"]
    sha256: str
    expires_at: int


class Controls(BaseModel):
    allowed_actions: list[Action]
    pending_action: Literal["pause", "cancel"] | None = None
    resume_stage: Literal["RESEARCHING", "EXECUTING"] | None = None
    checkpoint: Checkpoint | None = None
    retention_policy: Policy | None = None


class ControlResult(BaseModel):
    task_id: str
    status: str
    revision: int
    waiting_reason: str | None
    controls: Controls


def controls(status, record):
    record = record or {}
    actions = []
    if status not in _TERMINAL:
        if status in _ACTIVE and not record.get("pending_action"):
            actions.append("pause")
        elif status == "PAUSED":
            actions.append("resume")
        actions.append("cancel")
    if status not in (*_ACTIVE, "CANCELLING", "PAUSED"):
        record = {}
    return Controls(allowed_actions=actions, **record)


def _job(db, task_id):
    return db.execute("""
        SELECT job_id,operation_id,run_id,status,payload_json,lease_expires_at,worker_id
        FROM jobs WHERE task_id=? AND status IN ('QUEUED','RUNNING') AND cancel_requested_at IS NULL
        ORDER BY created_at DESC,rowid DESC LIMIT 1
    """, (task_id,)).fetchone()


def _digest(task_id, stage, row, output):
    return canonical_json_sha256([task_id, stage, row[0], row[1], row[2], json.loads(row[4]), output])


def publication_marker(task_id, stage, revision, row, output):
    return {
        "operation_id": row[1],
        "sha256": canonical_json_sha256([revision, _digest(task_id, stage, row, output)]),
    }


def publication_matches(db, task, row, output):
    marker = setting(db, "publication:" + row[0])
    if output is None:
        return marker is None  # A new dispatch has neither persisted result nor marker.
    return marker == publication_marker(task.task_id, task.status, task.revision, row, output)


def park_publication_failure(path, db, task_id, row, now, cause):
    marker = setting(db, "publication:" + row[0])
    put(db, "recovery:" + task_id, {
        "job_id": row[0], "operation_id": row[1], "run_id": row[2], "cause": cause,
        "checkpoint_sha256": marker.get("sha256") if isinstance(marker, dict) else None,
    }, now)
    park_uncertain(path, db, task_id, now)


def _park(path, db, task, row, now, output):
    job_id, operation_id, run_id = row[:3]
    if output is not None:
        put(db, "checkpoint:" + job_id, output, now)
    checkpoint = Checkpoint(
        checkpoint_id=uuid4().hex, job_id=job_id, operation_id=operation_id,
        boundary="publication" if output is not None else "dispatch",
        sha256=_digest(task.task_id, task.status, row, output), expires_at=now + _CHECKPOINT_TTL_MS,
    )
    put(db, "control:" + task.task_id, {
        "resume_stage": task.status, "checkpoint": checkpoint.model_dump(),
    }, now)
    db.execute("DELETE FROM settings WHERE key=?", ("publication:" + job_id,))
    db.execute("""
        UPDATE jobs SET status='QUEUED',worker_id=NULL,lease_expires_at=NULL,updated_at=? WHERE job_id=?
    """, (now, job_id))
    if run_id:
        db.execute("UPDATE runs SET status='QUEUED',updated_at=? WHERE run_id=?", (now, run_id))
    change_status(path, db, task.task_id, "PAUSED", now, run_id=run_id)


def park_if_requested(path, db, task, job, now, output):
    record = setting(db, "control:" + job.task_id)
    if not record or record.get("pending_action") != "pause" or record.get("job_id") != job.job_id:
        return False
    row = _job(db, job.task_id)
    if not row or row[0] != job.job_id or row[6] != job.worker_id:
        return False
    _park(path, db, task, row, now, output())
    return True


def _refs(value):
    if isinstance(value, list):
        for item in value:
            yield from _refs(item)
    if isinstance(value, dict):
        if {"artifact_id", "sha256", "size_bytes"} <= value.keys():
            yield ArtifactRef.model_validate({k: value[k] for k in ArtifactRef.model_fields})
        else:
            for item in value.values():
                yield from _refs(item)


async def _verified(path, task_id):
    # Check file bytes without holding a SQLite write lock. Recheck the digest under lock.
    with closing(connect(path)) as db:
        db.execute("BEGIN")
        control = setting(db, "control:" + task_id) or {}
        point = control.get("checkpoint")
        row = _job(db, task_id)
        if not point or not row or row[0] != point["job_id"]:
            return None
        output = setting(db, "checkpoint:" + row[0])
        digest = _digest(task_id, control["resume_stage"], row, output)
        if point["sha256"] != digest or (point["boundary"] == "publication") != (output is not None):
            return None
    return digest if await verify_output_artifacts(path, output) else None


async def verify_output_artifacts(path: Path, output: dict | None) -> bool:
    store = LocalArtifactStore(path)
    try:
        for ref in set(_refs(output)):
            if await store.verify_integrity(ref.artifact_id) != ref:
                return False
    except (ArtifactIntegrityError, ArtifactNotFound, OSError, ValueError):
        return False
    return True


def _discard_pending_output(db, task_id):
    db.execute("""
        DELETE FROM settings WHERE EXISTS (
            SELECT 1 FROM jobs WHERE task_id=? AND status IN ('QUEUED','RUNNING')
              AND settings.key IN ('checkpoint:' || job_id, 'publication:' || job_id)
        )
    """, (task_id,))


def fail_active_jobs(db, task_id, now):
    _discard_pending_output(db, task_id)
    db.execute("""
        UPDATE jobs SET status='FAILED',worker_id=NULL,lease_expires_at=NULL,updated_at=?
        WHERE task_id=? AND status IN ('QUEUED','RUNNING')
    """, (now, task_id))
    db.execute("""
        UPDATE runs SET status='FAILED',updated_at=? WHERE task_id=? AND status IN ('QUEUED','PROVISIONING','RUNNING')
    """, (now, task_id))
    db.execute("DELETE FROM settings WHERE key=?", ("control:" + task_id,))


def park_uncertain(path, db, task_id, now):
    fail_active_jobs(db, task_id, now)
    change_status(path, db, task_id, "WAITING_USER", now, reason="recovery_uncertain")


def finish_cancellation(path, db, task_id, now, *, acknowledged=None):
    record = setting(db, "control:" + task_id)
    if not record or record.get("pending_action") != "cancel":
        return
    if record.get("wait_for") and acknowledged != record["wait_for"] and now < record["lease_until"]:
        return
    if db.execute("""
        SELECT 1 FROM sandboxes WHERE task_id=? AND status<>'DESTROYED'
         AND NOT (status='STOPPED' AND retained_at IS NOT NULL AND retention_policy='retain_until_ttl'
                  AND requested_action IS NULL AND cleanup_reason IS NULL) LIMIT 1
    """, (task_id,)).fetchone():
        return
    db.execute("DELETE FROM settings WHERE key=?", ("control:" + task_id,))
    change_status(path, db, task_id, "CANCELLED", now)


def reconcile(path, *, acknowledged=None, task_id=None):
    with closing(connect(path)) as db:
        sql = """
            SELECT t.task_id,t.status FROM tasks t JOIN settings s ON s.key='control:' || t.task_id
            WHERE (:task IS NULL OR t.task_id=:task)
              AND (t.status='CANCELLING' OR (json_extract(s.value_json,'$.pending_action')='pause'
                  AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.task_id=t.task_id AND j.status='RUNNING'
                              AND j.job_id=json_extract(s.value_json,'$.job_id') AND j.lease_expires_at>:now)))
        """
        params = {"task": task_id, "now": time_ns() // 1_000_000}
        if not db.execute(sql, params).fetchone():
            return
        db.execute("BEGIN IMMEDIATE")
        for key, status in db.execute(sql, params).fetchall():
            if status == "CANCELLING":
                finish_cancellation(path, db, key, params["now"], acknowledged=acknowledged)
            else:
                row = _job(db, key)
                record = setting(db, "control:" + key)
                if status in _ACTIVE and row and row[0] == record["job_id"]:
                    if setting(db, "publication:" + row[0]) is None:
                        park_publication_failure(path, db, key, row, params["now"], "missing_publication")
                else:
                    # Another transition (e.g. a budget stop) already retired the job.
                    db.execute("DELETE FROM settings WHERE key=?", ("control:" + key,))
        db.execute("COMMIT")


def _cancel(path, db, task, command, now, row):
    task_id = task.task_id
    _discard_pending_output(db, task_id)
    policy = command.retention_policy
    record = {"pending_action": "cancel", "retention_policy": policy}
    if row and row[3] == "RUNNING" and not db.execute(
        "SELECT 1 FROM sandboxes WHERE task_id=? AND job_id=? AND status<>'DESTROYED'", (task_id, row[0]),
    ).fetchone():
        record.update(wait_for=row[6], lease_until=row[5])
    db.execute("""
        UPDATE sandboxes SET retention_policy=CASE WHEN job_id IN (
            SELECT job_id FROM jobs WHERE task_id=? AND lease_expires_at<=?
        ) OR requested_action='release' THEN 'destroy_on_stop' ELSE ? END,
        requested_action=CASE WHEN retained_at IS NOT NULL AND ?='destroy_on_stop'
                              THEN 'release' ELSE requested_action END,
        action_requested_at=CASE WHEN retained_at IS NOT NULL AND ?='destroy_on_stop'
                                 THEN ? ELSE action_requested_at END, updated_at=?
        WHERE task_id=? AND status<>'DESTROYED'
    """, (task_id, now, policy, policy, policy, now, now, task_id))
    db.execute("""
        UPDATE jobs SET status='CANCELLED',cancel_requested_at=?,worker_id=NULL,lease_expires_at=NULL,updated_at=?
        WHERE task_id=? AND status IN ('QUEUED','RUNNING')
    """, (now, now, task_id))
    db.execute("""
        UPDATE runs SET status='CANCELLED',updated_at=?
        WHERE task_id=? AND status IN ('QUEUED','PROVISIONING','RUNNING')
    """, (now, task_id))
    put(db, "control:" + task_id, record, now)
    change_status(path, db, task_id, "CANCELLING", now, run_id=row[2] if row else None)
    finish_cancellation(path, db, task_id, now)


async def control_task(path: Path, task_id: str, action: Action, command: TaskCommand, scope: str | None):
    verified = await _verified(path, task_id) if action == "resume" else None

    def apply(db, task, now):
        check_revision(task, command)
        key = "control:" + task_id
        record = setting(db, key) or {}
        row = _job(db, task_id)
        if action not in controls(task.status, record).allowed_actions:
            raise CommandConflict("invalid_transition", "当前任务状态不允许此操作。")
        if action == "cancel":
            _cancel(path, db, task, command, now, row)
        elif action == "pause":
            if not row:
                raise CommandConflict("invalid_transition", "任务没有可暂停的作业。")
            if row[3] == "QUEUED":
                output = setting(db, "checkpoint:" + row[0])
                if publication_matches(db, task, row, output):
                    _park(path, db, task, row, now, output)
                else:
                    park_publication_failure(path, db, task_id, row, now, "checkpoint_mismatch")
            elif row[5] <= now and setting(db, "publication:" + row[0]) is None:
                park_publication_failure(path, db, task_id, row, now, "missing_publication")
            else:
                # Recovery handles an expired publisher after the supervisor has reclaimed its sandbox.
                put(db, key, {"pending_action": "pause", "resume_stage": task.status, "job_id": row[0]}, now)
        else:
            grant = setting(db, "outbound:" + task_id)
            if (grant["scope"] if grant else None) != scope:
                raise OutboundDenied("原授权与当前配置不一致，无法恢复。")
            point = record.get("checkpoint")
            if (not verified or not point or not row or point["expires_at"] <= now
                    or verified != point["sha256"] or row[3] != "QUEUED"
                    or verified != _digest(task_id, record["resume_stage"], row, setting(db, "checkpoint:" + row[0]))):
                park_uncertain(path, db, task_id, now)
            else:
                db.execute("DELETE FROM settings WHERE key=?", (key,))
                stage = record["resume_stage"]
                db.execute("UPDATE jobs SET updated_at=? WHERE job_id=?", (now, row[0]))
                revision = change_status(path, db, task_id, stage, now, run_id=row[2])
                output = setting(db, "checkpoint:" + row[0])
                if output is not None:
                    put(db, "publication:" + row[0], publication_marker(task_id, stage, revision, row, output), now)
        status, revision, reason = db.execute(
            "SELECT status,revision,waiting_reason FROM tasks WHERE task_id=?", (task_id,),
        ).fetchone()
        return ControlResult(task_id=task_id, status=status, revision=revision, waiting_reason=reason,
                             controls=controls(status, setting(db, key))).model_dump(mode="json")

    return ControlResult.model_validate(perform(path, task_id, action, command, apply))
