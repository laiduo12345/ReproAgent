ALTER TABLE sandboxes ADD COLUMN started_at INTEGER;
ALTER TABLE sandboxes ADD COLUMN stopped_at INTEGER;
ALTER TABLE sandboxes ADD COLUMN sampled_at INTEGER;
ALTER TABLE sandboxes ADD COLUMN cpu_millicores INTEGER;
ALTER TABLE sandboxes ADD COLUMN memory_bytes INTEGER;

-- Older rows have no reliable activation time. Retention does record a confirmed stop.
UPDATE sandboxes SET stopped_at = retained_at WHERE retained_at IS NOT NULL;

-- Both the provider and the independent supervisor publish lifecycle transitions.
CREATE TRIGGER sandbox_lifetime AFTER UPDATE OF status ON sandboxes
WHEN NEW.status <> OLD.status AND NEW.status IN ('ACTIVE', 'STOPPED', 'EXPIRED', 'DESTROYED')
BEGIN
    UPDATE sandboxes SET
        started_at = CASE WHEN NEW.status = 'ACTIVE' THEN coalesce(started_at, NEW.updated_at) ELSE started_at END,
        stopped_at = CASE WHEN NEW.status <> 'ACTIVE' THEN coalesce(stopped_at, NEW.updated_at) ELSE stopped_at END
    WHERE sandbox_id = NEW.sandbox_id;
END;
