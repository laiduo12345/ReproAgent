-- Old sandboxes did not collect disk or peaks. Leave them unknown.
ALTER TABLE sandboxes ADD COLUMN disk_bytes INTEGER;
ALTER TABLE sandboxes ADD COLUMN layer_bytes INTEGER;
ALTER TABLE sandboxes ADD COLUMN peak_cpu INTEGER;
ALTER TABLE sandboxes ADD COLUMN peak_memory INTEGER;
ALTER TABLE sandboxes ADD COLUMN peak_disk INTEGER;
ALTER TABLE sandboxes ADD COLUMN resource_stop TEXT;

-- Index the artifacts belonging to each execution, including interrupted runs.
CREATE TABLE run_artifacts (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id) ON DELETE CASCADE,
    PRIMARY KEY (run_id, artifact_id)
) STRICT;

ALTER TABLE runs ADD COLUMN peak_disk INTEGER;
ALTER TABLE runs ADD COLUMN resource_stop TEXT;

INSERT OR IGNORE INTO run_artifacts
    SELECT r.run_id, a.artifact_id
      FROM runs r, json_tree(r.result_json) ref
      JOIN artifacts a ON ref.value = a.artifact_id
     WHERE ref.key = 'artifact_id';
