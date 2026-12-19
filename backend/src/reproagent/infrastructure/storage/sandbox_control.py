"""SQLite hand-off between resource owners, the orchestrator and the watchdog."""

from contextlib import closing
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from time import time_ns
from typing import Literal
from uuid import uuid4

from reproagent.application.task_control import finish_cancellation, reconcile
from reproagent.domain.state_machine import NotFound, TransitionError

from .database import connect
from .events import EventRepository


CLAIM_MS = 4_000
URGENT = {"lease_expired", "lease_lost", "step_timeout", "ttl_expired", "orphaned"}


class CleanupBusy(Exception):
    """Another process currently owns the Docker operation."""


class SandboxConflict(TransitionError):
    code = "sandbox_conflict"


_DETAILS = """
    SELECT s.sandbox_id, s.task_id, s.run_id, s.status, s.quota, s.retention_policy,
           s.started_at, s.stopped_at, s.ttl_expires_at, s.requested_action, s.action_requested_at,
           s.sampled_at, s.cpu_millicores, s.memory_bytes, s.disk_bytes, s.peak_cpu, s.peak_memory,
           s.peak_disk, s.resource_stop, c.reason, c.outcome,
           coalesce(json_extract(d.snapshot_json, '$.goal.value'),
                    json_extract(g.snapshot_json, '$.goal.value'), t.task_id) AS task_title
    FROM sandboxes s JOIN tasks t USING (task_id)
    LEFT JOIN review_drafts d ON d.task_id = t.task_id AND d.kind = 'goal'
    LEFT JOIN goal_versions g ON (g.task_id, g.goal_id, g.version) = (t.task_id, t.goal_id, t.goal_version)
    LEFT JOIN sandbox_cleanups c ON c.seq = (
        SELECT seq FROM sandbox_cleanups WHERE sandbox_id = s.sandbox_id ORDER BY seq DESC LIMIT 1
    )
"""


_SANDBOXES = """
    SELECT s.*, t.status AS task_status, j.status AS job_status, j.worker_id,
           j.lease_expires_at, j.cancel_requested_at,
           EXISTS (SELECT 1 FROM settings b WHERE b.key='budget-hold:' || j.job_id
                   AND j.status='RUNNING' AND json_extract(b.value_json,'$')=j.worker_id) AS budget_hold
      FROM sandboxes s JOIN tasks t USING (task_id)
      LEFT JOIN jobs j ON j.task_id = s.task_id AND j.job_id = s.job_id
"""
_WITHDRAWALS = """
    SELECT j.task_id, j.job_id, j.run_id, j.cancel_requested_at
      FROM jobs j JOIN tasks t USING (task_id)
     WHERE j.status IN ('QUEUED', 'CANCELLED')
       AND (j.cancel_requested_at IS NOT NULL OR t.status IN ('CANCELLING', 'CANCELLED'))
       AND NOT EXISTS (SELECT 1 FROM sandboxes s WHERE s.task_id = j.task_id AND s.job_id = j.job_id)
       AND NOT EXISTS (SELECT 1 FROM sandbox_cleanups c WHERE c.job_id = j.job_id AND c.sandbox_id IS NULL)
"""


def now_ms() -> int:
    return time_ns() // 1_000_000


@dataclass(frozen=True)
class Cleanup:
    sandbox_id: str
    provider_ref: str | None
    reason: str
    retain: bool
    action: str | None
    requested_at: int | None
    token: str
    input_volume: bool = False


def _reason(row: sqlite3.Row, now: int) -> str | None:
    if row["status"] == "DESTROYED":
        return row["requested_action"]
    if not row["budget_hold"] and row["step_expires_at"] is not None and row["step_expires_at"] <= now:
        return "step_timeout"
    if row["lease_expires_at"] is not None and row["lease_expires_at"] <= now:
        return "lease_expired"
    if row["job_status"] == "RUNNING" and row["lease_owner"] != row["worker_id"]:
        return "lease_lost"
    if (not row["budget_hold"] and row["ttl_expires_at"] <= now) or row["status"] == "EXPIRED":
        return "ttl_expired"
    if row["cleanup_reason"] in ("stop", "cancel") and row["requested_action"] == "release":
        return "release"
    if row["cleanup_reason"]:
        return row["cleanup_reason"]
    if row["requested_action"]:
        return row["requested_action"]
    if row["retained_at"] is not None:
        # A manual stop may have completed after task cancellation requested destruction.
        if row["task_status"] == "CANCELLING" and row["retention_policy"] == "destroy_on_stop":
            return "release"
        return None
    if (
        row["task_status"] in ("CANCELLING", "CANCELLED") or row["cancel_requested_at"] is not None
        or row["job_status"] == "CANCELLED"
    ):
        return "cancel"
    if row["job_status"] in ("QUEUED", "FAILED", "SUCCEEDED"):
        return "orphaned"
    if row["status"] == "STOPPED":
        return "stop"
    return None


class SandboxControl:
    def __init__(self, database: Path):
        self.database = database
        self.events = EventRepository(database)

    def details(self) -> list[sqlite3.Row]:
        with closing(connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            return db.execute(_DETAILS + " ORDER BY s.created_at DESC, s.sandbox_id").fetchall()

    def request(
        self, sandbox_id: str, action: Literal["stop", "release"], retention: str | None = None,
    ) -> sqlite3.Row:
        with closing(connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(_SANDBOXES + " WHERE s.sandbox_id = ?", (sandbox_id,)).fetchone()
            if row is None:
                raise NotFound("The sandbox does not exist.")
            now = now_ms()
            allowed = row["status"] in ("READY", "ACTIVE") or (
                action == "release" and row["status"] == "STOPPED"
            )
            if (not allowed or row["requested_action"] or row["cleanup_token"] or row["cleanup_reason"]
                    or _reason(row, now) not in (None, "stop")):
                raise SandboxConflict("沙箱状态已变化或正在清理，请刷新后核对。")
            db.execute("""
                UPDATE sandboxes SET requested_action = ?, action_requested_at = ?,
                    retention_policy = coalesce(?, retention_policy), updated_at = ?
                WHERE sandbox_id = ?
            """, (action, now, retention, now, sandbox_id))
            result = db.execute(_DETAILS + " WHERE s.sandbox_id = ?", (sandbox_id,)).fetchone()
            db.execute("COMMIT")
            return result

    def record_usage(self, sandbox_id: str, cpu: int, memory: int) -> bool:
        with closing(connect(self.database)) as db:
            return db.execute("""
                UPDATE sandboxes SET sampled_at = ?, cpu_millicores = ?, memory_bytes = ?,
                    peak_cpu = max(coalesce(peak_cpu,0),?), peak_memory = max(coalesce(peak_memory,0),?)
                WHERE sandbox_id = ? AND status = 'ACTIVE' AND requested_action IS NULL AND cleanup_reason IS NULL
            """, (now_ms(), cpu, memory, cpu, memory, sandbox_id)).rowcount == 1

    def record_disk(self, sandbox_id, layer, total, stop):
        with closing(connect(self.database)) as db:
            db.execute("""
                UPDATE sandboxes SET layer_bytes=?, disk_bytes=?, peak_disk=max(coalesce(peak_disk,0),?),
                    resource_stop=coalesce(resource_stop,?)
                WHERE sandbox_id=? AND status IN ('CREATING','READY','ACTIVE')
            """, (layer, total, total, stop, sandbox_id))

    def _audit(
        self, db: sqlite3.Connection, row: sqlite3.Row, reason: str, outcome: str, now: int,
        requested_at: int | None = None,
    ) -> None:
        queued = reason == "queue_withdrawal"
        sandbox_id = None if queued else row["sandbox_id"]
        db.execute("""
            INSERT INTO sandbox_cleanups (
                task_id, run_id, job_id, sandbox_id, reason, outcome, requested_at, recorded_at,
                ttl_expires_at, quota
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            row["task_id"], row["run_id"], row["job_id"], sandbox_id, reason, outcome,
            requested_at if requested_at is not None else row["cancel_requested_at"],
            now, None if queued else row["ttl_expires_at"], None if queued else row["quota"],
        ))
        # System log events require a Run. Task-only actions still have a durable cleanup record.
        if row["run_id"] is not None:
            self.events.append(
                connection=db, event_id=uuid4().hex, task_id=row["task_id"], run_id=row["run_id"],
                type="log", timestamp=now,
                payload={"channel": "system", "message": f"Sandbox {sandbox_id or 'queue'} {reason}: {outcome}"},
            )

    def due(self) -> list[str]:
        return [sandbox_id for sandbox_id, _ in self.pending()]

    def pending(self) -> list[tuple[str, bool]]:
        reconcile(self.database)
        with closing(connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            if db.execute(_WITHDRAWALS + " LIMIT 1").fetchone():
                db.execute("BEGIN IMMEDIATE")
                for row in db.execute(_WITHDRAWALS).fetchall():
                    self._audit(db, row, "queue_withdrawal", "no_container", now_ms())
                db.execute("COMMIT")
            now = now_ms()
            rows = db.execute(_SANDBOXES + """
                WHERE (s.status <> 'DESTROYED' OR s.requested_action IS NOT NULL)
                  AND (s.cleanup_expires_at IS NULL OR s.cleanup_expires_at <= ?)
                ORDER BY s.updated_at
            """, (now,))
            return [(row["sandbox_id"], reason in URGENT) for row in rows if (reason := _reason(row, now))]

    def unconfirmed(self) -> set[str]:
        with closing(connect(self.database)) as db:
            return {sid for sid, in db.execute("""
                SELECT sandbox_id FROM sandboxes WHERE status = 'DESTROYED' AND provider_ref IS NULL
                  AND (cleanup_token IS NULL OR cleanup_expires_at <= ?)
            """, (now_ms(),))}

    def rediscover(self, sandbox_id: str, container_id: str) -> None:
        # A late Docker create can outlive even the CLI's timeout. Pin its ID
        # before re-enqueuing so the ordinary identity checks still apply.
        with closing(connect(self.database)) as db:
            db.execute("""
                UPDATE sandboxes SET provider_ref = ?, status = 'CREATING', cleanup_reason = 'orphaned',
                                     cleanup_token = NULL, cleanup_expires_at = NULL
                 WHERE sandbox_id = ? AND provider_ref IS NULL AND status = 'DESTROYED'
                   AND (cleanup_token IS NULL OR cleanup_expires_at <= ?)
            """, (container_id, sandbox_id, now_ms()))

    def pin_container(self, work: Cleanup, container_id: str) -> bool:
        # If the provider rediscovers a late create, keep it eligible for takeover
        # even if the provider dies immediately after recording the immutable ID.
        with closing(connect(self.database)) as db:
            return db.execute("""
                UPDATE sandboxes SET provider_ref = ?,
                       status = CASE WHEN status = 'DESTROYED' THEN 'CREATING' ELSE status END
                 WHERE sandbox_id = ? AND provider_ref IS NULL AND cleanup_token = ? AND cleanup_expires_at > ?
            """, (container_id, work.sandbox_id, work.token, now_ms())).rowcount == 1

    def claim(self, sandbox_id: str, *, owner_release: bool = False) -> Cleanup | None:
        # Persist the decision before talking to Docker. A restarted process resumes incomplete work.
        with closing(connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(_SANDBOXES + " WHERE s.sandbox_id = ?", (sandbox_id,)).fetchone()
            if row is None:
                return None
            now = now_ms()
            if row["cleanup_expires_at"] is not None and row["cleanup_expires_at"] > now:
                if owner_release:
                    raise CleanupBusy
                return None
            reason = _reason(row, now)
            if reason is None and owner_release and row["retained_at"] is None:
                if row["status"] != "DESTROYED" or row["provider_ref"] is None:
                    reason = "owner_release"
            if reason is None:
                return None
            retain = (
                reason in ("stop", "cancel") and row["retention_policy"] == "retain_until_ttl"
                and row["requested_action"] != "release" and row["status"] != "DESTROYED"
            )
            token = uuid4().hex
            db.execute("""
                UPDATE sandboxes SET cleanup_reason = ?, cleanup_token = ?, cleanup_expires_at = ?
                 WHERE sandbox_id = ?
            """, (reason, token, now + CLAIM_MS, sandbox_id))
            db.execute("COMMIT")
            return Cleanup(
                sandbox_id, row["provider_ref"], reason, retain, row["requested_action"], row["action_requested_at"], token,
                input_volume=json.loads(row["quota"]).get("input_volume", False),
            )

    def renew(self, work: Cleanup) -> bool:
        with closing(connect(self.database)) as db:
            now = now_ms()
            return db.execute("""
                UPDATE sandboxes SET cleanup_expires_at = ?
                 WHERE sandbox_id = ? AND cleanup_token = ? AND cleanup_expires_at > ?
            """, (now + CLAIM_MS, work.sandbox_id, work.token, now)).rowcount == 1

    def complete(self, work: Cleanup, outcome: str) -> None:
        with closing(connect(self.database)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(_SANDBOXES + " WHERE s.sandbox_id = ?", (work.sandbox_id,)).fetchone()
            if row is None or row["cleanup_token"] != work.token:
                return
            now = now_ms()
            db.execute("""
                UPDATE sandboxes SET cleanup_token = NULL, cleanup_expires_at = NULL, updated_at = ?
                 WHERE sandbox_id = ?
            """, (now, work.sandbox_id))
            if (outcome == "absent" and row["status"] == "CREATING" and row["provider_ref"] is None
                    and now < row["created_at"] + 30_000):
                # Docker create may not have returned yet. Keep scanning by name
                # for its entire CLI timeout, even when the Worker has died.
                outcome = "awaiting_create"
            if outcome in ("retry", "awaiting_create"):
                last = db.execute(
                    "SELECT reason, outcome FROM sandbox_cleanups WHERE sandbox_id = ? ORDER BY seq DESC LIMIT 1",
                    (work.sandbox_id,),
                ).fetchone()
                if last and tuple(last) == (work.reason, outcome):
                    db.execute("COMMIT")
                    return
            else:
                retained = outcome == "retained"
                if retained and _reason(row, now) in ("lease_expired", "lease_lost", "step_timeout", "ttl_expired"):
                    # The next scan must forcibly remove the stopped container, even if the worker vanished
                    # while a manual stop was in flight. Preserve its deadlines until that scan.
                    db.execute("COMMIT")
                    return
                # Do not acknowledge a newer action submitted while the engine was busy.
                same_request = (
                    (row["requested_action"], row["action_requested_at"]) == (work.action, work.requested_at)
                )
                db.execute("""
                    UPDATE sandboxes SET status = ?, updated_at = ?, retained_at = ?,
                        step_expires_at = NULL, cleanup_reason = NULL,
                        requested_action = CASE WHEN ? THEN NULL ELSE requested_action END,
                        action_requested_at = CASE WHEN ? THEN NULL ELSE action_requested_at END
                    WHERE sandbox_id = ?
                """, (
                    "STOPPED" if retained else "DESTROYED", now, now if retained else None,
                    same_request, same_request, work.sandbox_id,
                ))
            self._audit(db, row, work.reason, outcome, now, work.requested_at)
            finish_cancellation(self.database, db, row["task_id"], now)
            db.execute("COMMIT")
