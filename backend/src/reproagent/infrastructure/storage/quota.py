"""Single-host admission shared by the API, Workers and Docker lifecycle records."""

from contextlib import closing
from pathlib import Path
import sqlite3
from time import time_ns

from .database import connect


# A running execute job reserves a slot between containers. Count every live
# container, including orphans, but don't count its reservation a second time.
USAGE = """
    WITH live AS (
        SELECT job_id FROM sandboxes WHERE status IN ('CREATING', 'READY', 'ACTIVE')
    )
    SELECT (SELECT count(*) FROM live) + (
        SELECT count(*) FROM jobs j WHERE j.kind = 'execute' AND j.status = 'RUNNING'
          AND NOT EXISTS (SELECT 1 FROM live WHERE live.job_id = j.job_id)
    ), coalesce((SELECT json_extract(value_json, '$') FROM settings WHERE key = 'sandbox_capacity'), 1)
"""


def configure_capacity(database: Path, capacity: int) -> None:
    if capacity < 1:
        raise ValueError("REPROAGENT_SANDBOX_CAPACITY must be a positive integer.")
    with closing(connect(database)) as db:
        db.execute(
            """INSERT INTO settings (key, value_json, updated_at) VALUES ('sandbox_capacity', ?, ?)
               ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at""",
            (str(capacity), time_ns() // 1_000_000),
        )


def fits_host(db: sqlite3.Connection, scope: str | None, available: tuple[int, int]) -> bool:
    """Charge all reservations plus the first eligible execute job against this host."""
    cpu, memory = db.execute(
        """
        WITH next_job AS (
            SELECT j.job_id FROM jobs j LEFT JOIN settings s ON s.key = 'outbound:' || j.task_id
             WHERE j.status = 'QUEUED' AND j.kind = 'execute' AND j.cancel_requested_at IS NULL
               AND json_extract(s.value_json, '$.scope') IS ?
             ORDER BY j.created_at, j.job_id LIMIT 1
        ), quotas(spec) AS (
            SELECT json_extract(p.snapshot_json, '$.environment_spec')
              FROM jobs j JOIN runs r ON j.run_id = r.run_id
              JOIN package_versions p ON (p.task_id, p.package_id, p.version)
                                      = (r.task_id, r.package_id, r.package_version)
             WHERE (j.status = 'RUNNING' AND j.kind = 'execute') OR j.job_id IN next_job
            UNION ALL
            SELECT quota FROM sandboxes s WHERE status IN ('CREATING', 'READY', 'ACTIVE')
               AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.job_id = s.job_id
                               AND j.kind = 'execute' AND j.status = 'RUNNING')
        )
        SELECT total(json_extract(spec, '$.cpu_millicores')), total(json_extract(spec, '$.memory_bytes'))
          FROM quotas
        """, (scope,),
    ).fetchone()
    return cpu <= available[0] and memory <= available[1]


def can_create(db: sqlite3.Connection, job_id: str | None, now: int) -> bool:
    """Called under the INSERT lock. Only the owning job can spend a reservation."""
    if job_id is None:
        used, capacity = db.execute(USAGE).fetchone()
        return used < capacity
    return db.execute(
        """SELECT 1 FROM jobs WHERE job_id = ? AND kind = 'execute' AND status = 'RUNNING'
           AND lease_expires_at > ? AND cancel_requested_at IS NULL
           AND NOT EXISTS (SELECT 1 FROM sandboxes WHERE job_id = ?
                           AND status IN ('CREATING', 'READY', 'ACTIVE'))""",
        (job_id, now, job_id),
    ).fetchone() is not None
