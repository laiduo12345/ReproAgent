"""Single-host admission shared by the API, Workers and Docker lifecycle records."""

from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import sqlite3
from time import time_ns

from .database import connect


# A running execute job reserves a slot between containers. Count every live
# container, including orphans, but don't count its reservation a second time.
_OCCUPIED = """
    WITH live AS (
        SELECT job_id, quota FROM sandboxes WHERE status IN ('CREATING', 'READY', 'ACTIVE')
    ), reserved AS (
        SELECT j.run_id FROM jobs j WHERE j.kind = 'execute' AND j.status = 'RUNNING'
          AND j.lease_expires_at > :now
          AND NOT EXISTS (SELECT 1 FROM live WHERE live.job_id = j.job_id)
    )
"""
USAGE = _OCCUPIED + """
    SELECT (SELECT count(*) FROM live) + (SELECT count(*) FROM reserved),
           coalesce((SELECT json_extract(value_json, '$') FROM settings WHERE key = 'sandbox_capacity'), 1)
"""


@dataclass(frozen=True)
class HostResources:
    cpu_millicores: int
    memory_bytes: int
    available_bytes: int
    disk_available: int | None = None
    layer_quota: bool = False


def configure_capacity(database: Path, capacity: int) -> None:
    if capacity < 1:
        raise ValueError("REPROAGENT_SANDBOX_CAPACITY must be a positive integer.")
    with closing(connect(database)) as db:
        db.execute(
            """INSERT INTO settings (key, value_json, updated_at) VALUES ('sandbox_capacity', ?, ?)
               ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at""",
            (str(capacity), time_ns() // 1_000_000),
        )


def fits_host(db: sqlite3.Connection, limits: HostResources, now: int, *, idle: bool) -> bool:
    """Charge all reservations plus the first eligible execute job against this host."""
    cpu, memory, total_cpu, total_memory, disk, total_disk = db.execute(
        _OCCUPIED + """, next_job AS (
            SELECT j.run_id FROM jobs j LEFT JOIN settings s ON s.key = 'outbound:' || j.task_id
             WHERE j.status = 'QUEUED' AND j.kind = 'execute' AND j.cancel_requested_at IS NULL
               AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.task_id=j.task_id AND t.status='PAUSED')
               AND json_extract(s.value_json, '$.scope') IS task_scope(j.task_id)
             ORDER BY j.created_at, j.job_id LIMIT 1
        ), quotas(incoming, spec) AS (
            SELECT r.run_id IN next_job, json_extract(p.snapshot_json, '$.environment_spec')
              FROM runs r
              JOIN package_versions p ON (p.task_id, p.package_id, p.version)
                                      = (r.task_id, r.package_id, r.package_version)
             WHERE r.run_id IN reserved OR r.run_id IN next_job
            UNION ALL
            SELECT 0, quota FROM live
        )
        SELECT total(json_extract(spec, '$.cpu_millicores')) FILTER (WHERE incoming),
               total(json_extract(spec, '$.memory_bytes')) FILTER (WHERE incoming),
               total(json_extract(spec, '$.cpu_millicores')), total(json_extract(spec, '$.memory_bytes')),
               total(json_extract(spec, '$.disk_bytes')) FILTER (WHERE incoming),
               total(json_extract(spec, '$.disk_bytes'))
          FROM quotas
        """, {"now": now},
    ).fetchone()
    # An impossible single request needs a terminal preflight verdict. Transient
    # pressure, even for the first job, must leave the approved run queued.
    if cpu > limits.cpu_millicores or memory > limits.memory_bytes:
        return idle
    if limits.disk_available is not None and total_disk > limits.disk_available:
        return idle and disk > limits.disk_available
    return total_cpu <= limits.cpu_millicores and total_memory <= limits.available_bytes


def can_create(db: sqlite3.Connection, job_id: str | None, now: int) -> bool:
    """Check the slot under the same INSERT lock as the Provider's owner check."""
    if job_id is None:
        used, capacity = db.execute(USAGE, {"now": now}).fetchone()
        return used < capacity
    return db.execute(
        """SELECT 1 FROM jobs WHERE job_id = ? AND kind = 'execute' AND status = 'RUNNING'
           AND lease_expires_at > ? AND cancel_requested_at IS NULL
           AND NOT EXISTS (SELECT 1 FROM sandboxes WHERE job_id = ?
                           AND status IN ('CREATING', 'READY', 'ACTIVE'))""",
        (job_id, now, job_id),
    ).fetchone() is not None
