-- The command deadline survives a hung worker even while its heartbeat is healthy.
ALTER TABLE sandboxes ADD COLUMN step_expires_at INTEGER;
ALTER TABLE sandboxes ADD COLUMN lease_owner TEXT;
ALTER TABLE sandboxes ADD COLUMN cleanup_reason TEXT;
ALTER TABLE sandboxes ADD COLUMN retained_at INTEGER;

CREATE TABLE sandbox_cleanups (
    seq INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks (task_id),
    run_id TEXT,
    job_id TEXT,
    sandbox_id TEXT REFERENCES sandboxes (sandbox_id),
    reason TEXT NOT NULL,
    outcome TEXT NOT NULL,
    requested_at INTEGER,
    recorded_at INTEGER NOT NULL,
    ttl_expires_at INTEGER,
    quota TEXT CHECK (json_valid(quota)),
    FOREIGN KEY (task_id, run_id) REFERENCES runs (task_id, run_id),
    FOREIGN KEY (task_id, job_id) REFERENCES jobs (task_id, job_id)
) STRICT;

CREATE INDEX sandbox_cleanup_history ON sandbox_cleanups (sandbox_id, seq);
CREATE UNIQUE INDEX sandbox_queue_withdrawal ON sandbox_cleanups (job_id)
    WHERE sandbox_id IS NULL;
