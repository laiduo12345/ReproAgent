-- Upgrade both pre-supervisor databases and installations already running v5.
ALTER TABLE sandboxes ADD COLUMN cleanup_token TEXT;
ALTER TABLE sandboxes ADD COLUMN cleanup_expires_at INTEGER;

UPDATE sandboxes AS s SET lease_owner = (
    SELECT j.worker_id FROM jobs j
     WHERE j.task_id = s.task_id AND j.job_id = s.job_id AND j.run_id IS s.run_id
       AND j.status = 'RUNNING'
) WHERE s.job_id IS NOT NULL AND s.status <> 'DESTROYED' AND s.lease_owner IS NULL;

-- Only unacknowledged creates need a late-arrival check.
CREATE INDEX sandbox_unconfirmed_removals ON sandboxes (sandbox_id)
    WHERE status = 'DESTROYED' AND provider_ref IS NULL;
